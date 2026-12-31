#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
image=${HA_IMAGE:-ghcr.io/home-assistant/home-assistant:2026.12.2}
port=${HA_PORT:-8125}

active_container=""
active_config=""
active_spec=""

cleanup_active() {
  local status=${1:-$?}
  if [[ -z $active_container ]]; then
    return 0
  fi
  local container=$active_container
  local config=$active_config
  local spec=$active_spec
  active_container=""
  active_config=""
  active_spec=""

  if [[ ${KEEP_HA:-0} == 1 ]]; then
    echo "Home Assistant retained: container=$container config=$config port=$port"
    return 0
  fi

  if (( status != 0 )); then
    local log_dir="$root/frontend/test-results"
    local log_file="$log_dir/home-assistant.log"
    mkdir -p "$log_dir"
    if docker logs "$container" >"$log_file" 2>&1; then
      echo "::group::Home Assistant logs ($spec)" >&2
      tail -n 80 "$log_file" >&2
      echo "::endgroup::" >&2
    fi
  fi
  docker rm -fv "$container" >/dev/null 2>&1 || true
  rm -f "$config/configuration.yaml" "$config/"*.png
  rmdir "$config" 2>/dev/null || true
}
trap 'cleanup_active $?' EXIT

run_spec() {
  local spec=$1
  local units=$2
  shift 2

  active_config=$(mktemp -d "${TMPDIR:-/tmp}/chihiros-ha-e2e.XXXXXXXX")
  active_container="chihiros-card-e2e-$$-${RANDOM}"
  active_spec=$spec

  # Home Assistant owns its configuration; the project integration is read-only.
  cat > "$active_config/configuration.yaml" <<YAML
default_config:
homeassistant:
  unit_system: $units
  time_zone: UTC
YAML
  docker run -d --name "$active_container" -p "127.0.0.1:${port}:8123" \
    -e CHIHIROS_FAKE_DEVICES=1 \
    -v /config -v "$active_config/configuration.yaml:/config/configuration.yaml:ro" \
    -v "$root/custom_components/chihiros:/config/custom_components/chihiros:ro" \
    "$image" >/dev/null

  local status=0
  (
    cd "$root/frontend"
    if [[ $spec == tests/screenshots.spec.js ]]; then
      HA_PORT="$port" CHIHIROS_SCREENSHOT_DIR="$active_config" npx playwright test "$spec" "$@"
      for image_name in overview pump pump-settings light light-periods light-curve heater co2 stirrer fan; do
        cp "$active_config/$image_name.png" "$root/docs/images/dashboard/$image_name.png"
      done
    else
      HA_PORT="$port" npx playwright test "$spec" "$@"
    fi
  ) || status=$?

  cleanup_active "$status"
  return "$status"
}

if [[ ${1:-} == --screenshots ]]; then
  shift
  run_spec tests/screenshots.spec.js metric "$@"
elif [[ ${1:-} == tests/*.spec.js ]]; then
  spec=$1
  shift
  run_spec "$spec" imperial "$@"
else
  # Each card spec owns a fresh HA instance and creates its own overview dashboard.
  for spec in \
    tests/card-lighting.spec.js \
    tests/card-climate.spec.js \
    tests/card-dosing.spec.js \
    tests/card-shell.spec.js; do
    run_spec "$spec" imperial "$@"
  done
fi
