#!/usr/bin/env bash
# One-Click Setup & Automated Start for the 3-Way Multi-Path BATS Live Video Demo.
#
# Recommended usage (directly on be0):
#   ./scripts/demo.sh up                                  # Setup + deploy + start default profile
#   ./scripts/demo.sh up --profile configs/demo_path_fault.yaml
#   ./scripts/demo.sh start --profile configs/demo_default.yaml
#   ./scripts/demo.sh set --error-a 26.5 --error-b 0 --redundancy-single 25 --cap-a 20
#   ./scripts/demo.sh status
#   ./scripts/demo.sh stop
#
# From a dev laptop (automatically syncs repo to be0 and executes there):
#   ./scripts/demo.sh --remote be0 up --profile configs/demo_default.yaml

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ANSIBLE_DIR="${REPO_ROOT}/infra/ansible"
DEFAULT_PROFILE="configs/demo_default.yaml"

REMOTE_HOST=""
REMOTE_DIR="/home/nclab/multi-path-bats"
SKIP_MESH=0
PERSIST_MESH=0
PROFILE=""
EXTRA_ARGS=()

usage() {
  cat <<EOF
Usage: $(basename "$0") [global options] <command> [command options]

Commands:
  up       Full setup (DSCP mesh + build + 12-VM deploy) AND start live demo
  setup    Only run Ansible mesh setup, C build, and 12-VM binary deployment
  start    Start 3-way live demo + interactive Web UI using a profile
  set      Atomically update runtime parameters via be0 control API
  status   Show live parameters and 3-way decode/survival statistics
  stop     Stop all streams, Web UI, VLC players, and clear tc rules

Options:
  --profile FILE   YAML/JSON profile path (default: ${DEFAULT_PROFILE})
  --skip-mesh      Skip re-applying 4x4 DSCP mesh routes during setup/up
  --persist-mesh   Persist 4x4 DSCP mesh routes via systemd during setup/up
  --remote HOST    Sync repo to HOST (e.g. be0) via rsync and run there
  -h, --help       Show this help
EOF
}

# Parse global options before/around command
CMD=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --remote)
      REMOTE_HOST="$2"; shift 2 ;;
    --remote-dir)
      REMOTE_DIR="$2"; shift 2 ;;
    --skip-mesh)
      SKIP_MESH=1; shift ;;
    --persist-mesh)
      PERSIST_MESH=1; shift ;;
    --profile)
      PROFILE="$2"; shift 2 ;;
    -h|--help)
      usage; exit 0 ;;
    up|setup|start|set|status|stop)
      if [[ -z "$CMD" ]]; then
        CMD="$1"; shift
      else
        EXTRA_ARGS+=("$1"); shift
      fi ;;
    *)
      EXTRA_ARGS+=("$1"); shift ;;
  esac
done

if [[ -z "$CMD" ]]; then
  usage
  exit 1
fi

# If --remote is specified, sync repo (and sibling bats/ if present) to be0 and run there
if [[ -n "$REMOTE_HOST" ]]; then
  echo "[demo] Syncing multi-path-bats to ${REMOTE_HOST}:${REMOTE_DIR} ..."
  ssh -o BatchMode=yes "${REMOTE_HOST}" "mkdir -p ${REMOTE_DIR}"
  rsync -az --delete --exclude '.git' --exclude 'build' --exclude 'results' \
    "${REPO_ROOT}/" "${REMOTE_HOST}:${REMOTE_DIR}/"
  if [[ -d "${REPO_ROOT}/../bats" ]]; then
    echo "[demo] Syncing sibling bats/ codec to ${REMOTE_HOST}:$(dirname "${REMOTE_DIR}")/bats ..."
    rsync -az --exclude '.git' \
      "${REPO_ROOT}/../bats/" "${REMOTE_HOST}:$(dirname "${REMOTE_DIR}")/bats/"
  fi

  FORWARD_ARGS=()
  [[ $SKIP_MESH -eq 1 ]] && FORWARD_ARGS+=(--skip-mesh)
  [[ $PERSIST_MESH -eq 1 ]] && FORWARD_ARGS+=(--persist-mesh)
  [[ -n "$PROFILE" ]] && FORWARD_ARGS+=(--profile "$PROFILE")
  FORWARD_ARGS+=("$CMD")
  if [[ ${#EXTRA_ARGS[@]} -gt 0 ]]; then
    FORWARD_ARGS+=("${EXTRA_ARGS[@]}")
  fi

  printf -v QUOTED_ARGS '%q ' "${FORWARD_ARGS[@]}"
  if [[ -t 0 ]]; then
    exec ssh -t "${REMOTE_HOST}" "cd ${REMOTE_DIR} && bash scripts/demo.sh ${QUOTED_ARGS}"
  else
    exec ssh "${REMOTE_HOST}" "cd ${REMOTE_DIR} && bash scripts/demo.sh ${QUOTED_ARGS}"
  fi
fi

resolve_profile() {
  local p="${PROFILE:-$DEFAULT_PROFILE}"
  if [[ "$p" != /* && -f "${REPO_ROOT}/${p}" ]]; then
    echo "${REPO_ROOT}/${p}"
  else
    echo "$p"
  fi
}

run_setup() {
  echo "[demo] Step 1/2: Running Ansible deployment (mesh + build + 12-VM sync)..."
  if ! command -v ansible-playbook >/dev/null 2>&1; then
    echo "[demo] ERROR: ansible-playbook not found on this host." >&2
    echo "[demo] Tip: run on be0, or invoke with: ./scripts/demo.sh --remote be0 ${CMD}" >&2
    exit 1
  fi
  local extra_vars="setup_mesh=$([[ $SKIP_MESH -eq 1 ]] && echo false || echo true)"
  extra_vars="${extra_vars} persist_mesh=$([[ $PERSIST_MESH -eq 1 ]] && echo true || echo false)"
  (
    chmod 755 "${ANSIBLE_DIR}" 2>/dev/null || true
    cd "${ANSIBLE_DIR}"
    ANSIBLE_CONFIG="${ANSIBLE_DIR}/ansible.cfg" \
      ansible-playbook -i "${ANSIBLE_DIR}/inventory.ini" playbooks/deploy_demo.yml -e "${extra_vars}"
  )
}

run_start() {
  local prof_path
  prof_path="$(resolve_profile)"
  echo "[demo] Step 2/2: Starting 3-Way Live Video Demo with profile: ${prof_path}"
  if [[ ${#EXTRA_ARGS[@]} -gt 0 ]]; then
    python3 "${SCRIPT_DIR}/live_3way_demo.py" start --profile "${prof_path}" "${EXTRA_ARGS[@]}"
  else
    python3 "${SCRIPT_DIR}/live_3way_demo.py" start --profile "${prof_path}"
  fi
}

case "$CMD" in
  setup)
    run_setup
    ;;
  start)
    run_start
    ;;
  up)
    T0=$(date +%s)
    run_setup
    run_start
    T1=$(date +%s)
    echo "[demo] Automated setup & start finished in $((T1 - T0))s."
    ;;
  set)
    python3 "${SCRIPT_DIR}/live_3way_demo.py" set "${EXTRA_ARGS[@]}"
    ;;
  status)
    python3 "${SCRIPT_DIR}/live_3way_demo.py" status "${EXTRA_ARGS[@]}"
    ;;
  stop)
    python3 "${SCRIPT_DIR}/live_3way_demo.py" stop
    ;;
esac
