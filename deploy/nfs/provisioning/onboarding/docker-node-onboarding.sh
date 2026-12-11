#!/usr/bin/env bash
# docker-node-onboarding.sh - Docker engine, Tailscale, and the Hawser (edge) agent in one run.
#
# Served by the PXE HTTP service, so a freshly installed node needs no checkout:
#   curl -fsS http://192.168.2.210/onboarding/docker-node-onboarding.sh \
#     | sudo DOCKHAND_SERVER_URL=wss://<dockhand>/api/hawser/connect \
#            HAWSER_TOKEN=... bash -s -- --host NAME
#
# Usage: sudo bash docker-node-onboarding.sh [--full] [--no-docker] [--no-tailnet] [--host NAME]
#   --full        Docker + Tailscale + Hawser (the default)
#   --no-docker   skip the Docker engine, and with it the Hawser agent (it manages containers)
#   --no-tailnet  skip installing Tailscale and joining the tailnet
#   --host NAME   OS, tailnet and Hawser name (default: hostname -s)
#
# Environment:
#   DOCKHAND_SERVER_URL  wss://<dockhand>/api/hawser/connect   (required for Hawser)
#   HAWSER_TOKEN         agent token, Dockhand -> Settings -> Environments (required)
#   TS_AUTHKEY           tailnet auth key; without one tailscale up prints a login URL
#   HAWSER_IMAGE         agent image (default ghcr.io/finsys/hawser:latest)
#   STACKS_DIR           stacks directory mounted into the agent (default /opt/hawser-stacks)
#
# Hawser is installed in edge mode: the agent dials out over a WebSocket, so the host needs
# no inbound port and works behind NAT. Dockhand must be reachable over the tailnet, which
# is why Tailscale comes first.
#
# Everything is idempotent: re-running changes nothing that is already correct.
set -Eeuo pipefail
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a NEEDRESTART_SUSPEND=1

DOCKHAND_SERVER_URL="${DOCKHAND_SERVER_URL:-}"
HAWSER_TOKEN="${HAWSER_TOKEN:-}"
TS_AUTHKEY="${TS_AUTHKEY:-}"
HAWSER_IMAGE="${HAWSER_IMAGE:-ghcr.io/finsys/hawser:latest}"
STACKS_DIR="${STACKS_DIR:-/opt/hawser-stacks}"
CONF_PATH=/etc/hawser/config

DOCKER=1; TAILNET=1; HOST_OVERRIDE=""; SELFTEST=0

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

docker_ok() { command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; }

# Tailnet names are DNS labels: they end up in MagicDNS and in the container env file.
valid_host() { [[ "$1" =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$ ]]; }

# Debian's installer writes "127.0.1.1 <name>"; leave it behind and sudo warns about an
# unresolvable host. Returns 1 when there is no such line to rewrite.
set_hosts_name() {
  grep -qE '^127\.0\.1\.1[[:space:]]' "$1" || return 1
  perl -pi -e "s/^127\.0\.1\.1\s+.*/127.0.1.1\t${HOST}/" "$1"
}

usage() {
  cat <<'USAGE'
docker-node-onboarding.sh - Docker engine + Tailscale + the Hawser (edge) agent.

Usage: sudo bash docker-node-onboarding.sh [options]
  --full        Docker + Tailscale + Hawser (the default)
  --no-docker   skip the Docker engine, and with it the Hawser agent
  --no-tailnet  skip installing Tailscale and joining the tailnet
  --host NAME   OS, tailnet and Hawser name (default: hostname -s)
  --self-test   parse/validate/render checks only; no root, no system changes
  --help        This text

Environment:
  DOCKHAND_SERVER_URL  wss://<dockhand>/api/hawser/connect  (required for Hawser)
  HAWSER_TOKEN         agent token from Dockhand (required for Hawser)
  TS_AUTHKEY           tailnet auth key; without one tailscale up prints a login URL
USAGE
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --full)      DOCKER=1; TAILNET=1;   shift ;;
      --no-docker) DOCKER=0;              shift ;;
      --no-tailnet) TAILNET=0;            shift ;;
      --host)      HOST_OVERRIDE="$2";    shift 2 ;;
      --self-test) SELFTEST=1;            shift ;;
      -h|--help)   usage; exit 0 ;;
      *) die "unknown option: $1 (try --help)" ;;
    esac
  done
}

# The agent reads this as --env-file, so the token survives container recreation and is
# never on a command line. 0600 root: the token is a credential.
render_hawser_conf() {
  local TARGET_PATH="$1"
  ( umask 077
    cat > "$TARGET_PATH" <<EOF
# Managed by docker-node-onboarding.sh — Hawser edge mode
DOCKHAND_SERVER_URL=${DOCKHAND_SERVER_URL}
TOKEN=${HAWSER_TOKEN}
AGENT_NAME=${HOST}
STACKS_DIR=${STACKS_DIR}
EOF
  )
}

# Drift check: a correct container is left alone, anything else is recreated.
hawser_matches() {
  local cur_image cur_url cur_name
  cur_image=$(docker container inspect -f '{{.Config.Image}}' hawser 2>/dev/null || true)
  cur_url=$(docker container inspect -f '{{range .Config.Env}}{{println .}}{{end}}' hawser 2>/dev/null \
            | sed -n 's/^DOCKHAND_SERVER_URL=//p' || true)
  cur_name=$(docker container inspect -f '{{range .Config.Env}}{{println .}}{{end}}' hawser 2>/dev/null \
             | sed -n 's/^AGENT_NAME=//p' || true)
  [[ $cur_image == "$HAWSER_IMAGE" && $cur_url == "$DOCKHAND_SERVER_URL" && $cur_name == "$HOST" ]]
}

# ---------------- self-test (no root, no system changes) ----------------
self_test() {
  local TMP_DIR; TMP_DIR=$(mktemp -d /tmp/onboard-docker.XXXXXX)
  trap 'rm -rf "$TMP_DIR"' EXIT

  DOCKHAND_SERVER_URL="wss://dockhand.example/api/hawser/connect"
  HAWSER_TOKEN="selftest-token"
  HOST="docker-node-selftest"

  render_hawser_conf "$TMP_DIR/config"
  grep -qx 'DOCKHAND_SERVER_URL=wss://dockhand.example/api/hawser/connect' "$TMP_DIR/config" \
    || die "rendered env file lost DOCKHAND_SERVER_URL"
  grep -qx "TOKEN=selftest-token" "$TMP_DIR/config" || die "rendered env file lost TOKEN"
  grep -qx "AGENT_NAME=$HOST" "$TMP_DIR/config" || die "rendered env file lost AGENT_NAME"
  [[ $(stat -c '%a' "$TMP_DIR/config") == 600 ]] || die "env file is not mode 0600 (holds the token)"

  valid_host "$HOST" || die "rejected a valid hostname"
  if valid_host "bad name"; then die "accepted a hostname with a space"; fi
  if valid_host "-leading-dash"; then die "accepted a hostname starting with a dash"; fi
  if valid_host ""; then die "accepted an empty hostname"; fi

  printf '127.0.0.1 localhost\n127.0.1.1\toldbox oldbox.example\n10.0.0.9 nas\n' > "$TMP_DIR/hosts"
  set_hosts_name "$TMP_DIR/hosts" || die "did not rewrite the 127.0.1.1 line"
  grep -qx "$(printf '127.0.1.1\t%s' "$HOST")" "$TMP_DIR/hosts" \
    || die "rewritten hosts file does not name $HOST"
  grep -qx '10.0.0.9 nas' "$TMP_DIR/hosts" || die "rewrite damaged an unrelated hosts line"
  printf '127.0.0.1 localhost\n' > "$TMP_DIR/hosts-noline"
  if set_hosts_name "$TMP_DIR/hosts-noline"; then die "rewrote a hosts file with no 127.0.1.1 line"; fi

  parse_args --no-docker --no-tailnet
  [[ $DOCKER -eq 0 && $TAILNET -eq 0 ]] || die "--no-docker/--no-tailnet did not clear the flags"
  parse_args --full
  [[ $DOCKER -eq 1 && $TAILNET -eq 1 ]] || die "--full did not restore both flags"
  parse_args --host some-host --no-docker
  [[ $HOST_OVERRIDE == some-host && $DOCKER -eq 0 ]] || die "--host/--no-docker not parsed"
  if ( parse_args --bogus ) 2>/dev/null; then die "accepted an unknown option"; fi

  printf '\n%s \033[1;32mSELF-TEST OK\033[0m — flags, hostname validation and env rendering\n' "$(TS)"
  exit 0
}

parse_args "$@"
HOST="${HOST_OVERRIDE:-$(hostname -s)}"
valid_host "$HOST" || die "--host '$HOST' is not a DNS label (letters, digits, dashes, <=63)"

[[ $SELFTEST -eq 1 ]] && self_test
[[ $EUID -eq 0 ]] || die "run as root (sudo bash docker-node-onboarding.sh ...)"

HAWSER=0
if [[ $DOCKER -eq 1 ]]; then HAWSER=1; fi
if [[ $HAWSER -eq 1 ]]; then
  [[ -n $DOCKHAND_SERVER_URL ]] || die "DOCKHAND_SERVER_URL is not set (wss://<dockhand>/api/hawser/connect); pass --no-docker to skip Hawser"
  [[ -n $HAWSER_TOKEN ]] || die "HAWSER_TOKEN is not set (Dockhand -> Settings -> Environments); pass --no-docker to skip Hawser"
  [[ $DOCKHAND_SERVER_URL == wss://* ]] || die "DOCKHAND_SERVER_URL must start with wss:// (edge mode dials out)"
  # The env file is line-based, so a value with whitespace would silently truncate.
  [[ $DOCKHAND_SERVER_URL != *[[:space:]]* ]] || die "DOCKHAND_SERVER_URL contains whitespace"
  [[ $HAWSER_TOKEN != *[[:space:]]* ]] || die "HAWSER_TOKEN contains whitespace (quote it, or regenerate it)"
fi

# ---------------- 1. platform + plan ----------------
stage "Platform and plan"
. /etc/os-release
# --host is the whole host name: OS, tailnet and Dockhand all agree, so the node reads the
# same everywhere and `sudo` does not warn about an unresolvable 127.0.1.1 entry.
CURRENT_HOST=$(hostname -s)
if [[ $CURRENT_HOST != "$HOST" ]]; then
  run 30 "hostnamectl set-hostname $HOST" -- hostnamectl set-hostname "$HOST"
  if set_hosts_name /etc/hosts; then log "updated /etc/hosts 127.0.1.1 -> ${HOST}"; fi
  log "system hostname ${CURRENT_HOST} -> ${HOST}"
else
  log "system hostname already ${HOST}"
fi
log "platform    = ${PRETTY_NAME:-unknown}"
log "host        = ${HOST}"
[[ $DOCKER -eq 1 ]]   && log "docker      = install" || log "docker      = skipped (--no-docker)"
[[ $TAILNET -eq 1 ]]  && log "tailscale   = install and join" || log "tailscale   = skipped (--no-tailnet)"
if [[ $HAWSER -eq 1 ]]; then
  log "hawser      = edge -> ${DOCKHAND_SERVER_URL}"
  log "hawser name = ${HOST}"
  log "stacks dir  = ${STACKS_DIR}"
else
  log "hawser      = skipped (needs docker)"
fi
[[ $TAILNET -eq 1 && $HAWSER -eq 1 ]] && log "note        = the agent dials Dockhand over the tailnet, tailscale comes first"
stage_done

# ---------------- 2. preflight ----------------
stage "Preflight: curl, DNS, HTTPS"
MISSING_DEPS=()
for dep in curl ca-certificates; do
  dpkg-query -W -f='${Status}' "$dep" 2>/dev/null | grep -q "install ok installed" || MISSING_DEPS+=("$dep")
done
if (( ${#MISSING_DEPS[@]} )); then
  log "installing missing dependencies: ${MISSING_DEPS[*]}"
  run 300 "apt-get update (bootstrap)" -- apt-get "${APT_NET_OPTS[@]}" "${APT_OPTS[@]}" update
  run 300 "apt-get install deps" -- apt-get "${APT_NET_OPTS[@]}" "${APT_OPTS[@]}" install -y "${MISSING_DEPS[@]}"
fi
if fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; then
  warn "apt/dpkg lock HELD by pid(s): $(fuser /var/lib/dpkg/lock-frontend 2>/dev/null | tr -s ' ')"
  warn "  → inspect: ps -fp <pid>  |  journalctl -u unattended-upgrades -n 20"
else
  log "apt lock free"
fi
if [[ $DOCKER -eq 1 ]]; then
  run 20 "DNS resolve get.docker.com" -- getent ahostsv4 get.docker.com
fi
if [[ $TAILNET -eq 1 ]]; then
  run 20 "DNS resolve tailscale.com" -- getent ahostsv4 tailscale.com
fi
stage_done

# ---------------- 3. Docker engine ----------------
stage "Docker engine"
if [[ $DOCKER -ne 1 ]]; then
  log "--no-docker passed — skipping engine and agent install"
elif docker_ok; then
  log "already installed and answering: $(docker --version)"
else
  log "installing from get.docker.com (adds Docker's apt repository and keyring)"
  run 600 "docker install" -- sh -c 'curl -fsSL https://get.docker.com | sh'
fi
if [[ $DOCKER -eq 1 ]]; then
  run 60 "systemctl enable --now docker" -- systemctl enable --now docker
  docker_ok || die "docker daemon is not answering — journalctl -u docker -n 50"
  log "engine      = $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo '?')"
  if [[ -n ${SUDO_USER:-} ]] && ! id -nG "$SUDO_USER" 2>/dev/null | tr ' ' '\n' | grep -qx docker; then
    run 30 "usermod -aG docker $SUDO_USER" -- usermod -aG docker "$SUDO_USER"
    log "$SUDO_USER added to the docker group — takes effect on their next login"
  fi
  warn "NOTE: docker group membership is effectively root-equivalent (socket access)"
fi
stage_done

# ---------------- 4. Tailscale ----------------
stage "Tailscale"
if [[ $TAILNET -ne 1 ]]; then
  log "--no-tailnet passed — skipping tailscale install and join"
else
  if command -v tailscale >/dev/null 2>&1; then
    log "already installed: $(tailscale version 2>/dev/null | head -n1)"
  else
    run 300 "tailscale install" -- sh -c 'curl -fsSL https://tailscale.com/install.sh | sh'
  fi
  run 60 "systemctl enable --now tailscaled" -- systemctl enable --now tailscaled

  # up is idempotent and applies --hostname on join and on rename alike.
  TS_UP_ARGS=( up --hostname "$HOST" --accept-routes )
  if [[ -n $TS_AUTHKEY ]]; then
    TS_UP_ARGS+=( --auth-key "$TS_AUTHKEY" )
  else
    log "no TS_AUTHKEY: tailscale up will print a login URL — open it and approve this host"
  fi
  # 15 minutes: the operator has to click through the login page on the first join.
  run 900 "tailscale up" -- tailscale "${TS_UP_ARGS[@]}"

  TS_IP=$(timeout 15 tailscale ip -4 2>/dev/null | head -n1 || true)
  [[ -n $TS_IP ]] || die "tailscale is installed but has no IPv4 yet — run 'tailscale status' and finish the login"
  log "tailnet ip  = ${TS_IP}"
  log "tailnet name= $(timeout 15 tailscale status --json 2>/dev/null \
      | grep -o '"DNSName": *"[^"]*"' | head -n1 | cut -d'"' -f4 || true)"
fi
stage_done

# ---------------- 5. Hawser (edge) ----------------
stage "Hawser agent (edge mode)"
if [[ $HAWSER -ne 1 ]]; then
  log "skipped — no docker to manage"
else
  install -d -m 0755 /etc/hawser "$STACKS_DIR"
  render_hawser_conf "$CONF_PATH"
  chmod 600 "$CONF_PATH"
  log "config      = ${CONF_PATH} ($(stat -c '%U:%G %a' "$CONF_PATH"))"

  if docker container inspect hawser >/dev/null 2>&1 \
     && [[ $(docker container inspect -f '{{.State.Running}}' hawser 2>/dev/null) == true ]] \
     && hawser_matches; then
    log "hawser already running with this image, server and name — no change"
  else
    if docker container inspect hawser >/dev/null 2>&1; then
      log "config drift or stopped — recreating"
      run 30 "docker rm -f hawser" -- docker rm -f hawser
    fi
    run 300 "docker pull $HAWSER_IMAGE" -- docker pull "$HAWSER_IMAGE"
    # Edge mode: outbound WebSocket only, so no published ports.
    run 60 "docker run hawser" -- docker run -d \
      --name hawser \
      --restart unless-stopped \
      -v /var/run/docker.sock:/var/run/docker.sock \
      -v "${STACKS_DIR}:${STACKS_DIR}" \
      --env-file "$CONF_PATH" \
      "$HAWSER_IMAGE"
  fi
fi
stage_done

# ---------------- 6. verify ----------------
stage "Verify"
if [[ $DOCKER -eq 1 ]]; then
  docker info --format 'engine      = {{.ServerVersion}} / {{.Driver}} / {{.OperatingSystem}}' || true
fi
if [[ $TAILNET -eq 1 ]]; then
  timeout 20 tailscale status --peers=false 2>/dev/null | head -n1 || warn "tailscale status unavailable"
fi
if [[ $HAWSER -eq 1 ]]; then
  read -r RUNNING RESTARTS <<<"$(docker container inspect -f '{{.State.Running}} {{.RestartCount}}' hawser 2>/dev/null || echo 'missing 0')"
  [[ $RUNNING == true ]] || die "hawser is not running — docker logs hawser"
  [[ $RESTARTS -eq 0 ]] || warn "hawser has restarted ${RESTARTS}x — check docker logs hawser (token or reachability)"
  log "hawser      = running (restarts: ${RESTARTS})"
  log "last agent log lines (the agent says nothing until Dockhand answers):"
  docker logs --tail 10 hawser 2>&1 | sed 's/^/    /' || true
  if docker logs --tail 200 hawser 2>&1 | grep -qiE 'unauthor|forbidden|invalid token|dial tcp|i/o timeout'; then
    warn "agent log reports a connection or token problem — regenerate the token in Dockhand and re-run"
  fi
fi
stage_done

# ---------------- 7. summary ----------------
TS_SUMMARY="skipped"
if [[ $TAILNET -eq 1 ]]; then TS_SUMMARY=$(timeout 10 tailscale ip -4 2>/dev/null | head -n1 || true); fi
[[ -n $TS_SUMMARY ]] || TS_SUMMARY="no address"
HAWSER_SUMMARY="skipped"
if [[ $HAWSER -eq 1 ]]; then HAWSER_SUMMARY="edge -> ${DOCKHAND_SERVER_URL}"; fi
DOCKER_SUMMARY="skipped"
if [[ $DOCKER -eq 1 ]]; then DOCKER_SUMMARY=$(docker --version 2>/dev/null || echo unknown); fi
CONF_LINE="not written"
if [[ $HAWSER -eq 1 ]]; then CONF_LINE="${CONF_PATH}   (holds the token, mode 0600)"; fi

cat <<EOF

================================================================================
 ONBOARDING SUMMARY
================================================================================

 Host name        : ${HOST}   (OS hostname, tailnet name, Dockhand agent name)
 Docker           : ${DOCKER_SUMMARY}
 Tailscale        : ${TS_SUMMARY}
 Hawser           : ${HAWSER_SUMMARY}
 Hawser config    : ${CONF_LINE}
 Stacks dir       : ${STACKS_DIR}

EOF

if [[ $HAWSER -eq 1 ]]; then
cat <<EOF
--- Dockhand: finish the registration ---------------------------------------
  Settings -> Environments -> Hawser: the agent appears as "${HOST}" once it dials in.
  If it does not, check: docker logs hawser  |  tailscale status  |  the token

EOF
fi

cat <<EOF
 Re-run this script any time; every step is idempotent.
================================================================================
EOF

printf '\n%s \033[1;32mDONE\033[0m — total %ds\n' "$(TS)" "$(( SECONDS - T0 ))"
