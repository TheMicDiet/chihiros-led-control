#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
image=${HA_IMAGE:-ghcr.io/home-assistant/home-assistant:2026.12.2}
port=${HA_PORT:-8125}
artifacts_root="$root/frontend/e2e-artifacts"

default_retries=0
if [[ -n ${CI:-} && ${CI} != false && ${CI} != 0 ]]; then
  default_retries=1
fi
max_retries=${HA_E2E_RETRIES:-$default_retries}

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

save_attempt_artifacts() {
  local spec=$1
  local attempt=$2
  local slug
  slug=$(basename "$spec" .spec.js)
  local dest="$artifacts_root/${slug}-attempt-${attempt}"
  mkdir -p "$dest"
  if [[ -d "$root/frontend/test-results" ]]; then
    cp -r "$root/frontend/test-results" "$dest/test-results"
  fi
  if [[ -d "$root/frontend/playwright-report" ]]; then
    cp -r "$root/frontend/playwright-report" "$dest/playwright-report"
  fi
}

run_once() {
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

run_spec() {
  local spec=$1
  local units=$2
  shift 2

  local max_attempts=$((max_retries + 1))
  local attempt=1
  local status=0

  while (( attempt <= max_attempts )); do
    status=0
    run_once "$spec" "$units" "$@" || status=$?
    if (( status == 0 )); then
      if (( attempt > 1 )); then
        echo "::warning::Dashboard E2E spec $spec passed on attempt $attempt/$max_attempts (previous failure artifacts saved in frontend/e2e-artifacts/)" >&2
      fi
      return 0
    fi
    if [[ ${KEEP_HA:-0} != 1 ]]; then
      save_attempt_artifacts "$spec" "$attempt"
    fi
    if (( attempt < max_attempts )); then
      echo "::warning::Dashboard E2E spec $spec failed on attempt $attempt/$max_attempts; retrying with a fresh Home Assistant container" >&2
    fi
    attempt=$((attempt + 1))
  done

  return "$status"
}

rm -rf "$artifacts_root"

first=${1:-}
first=${first#./}

if [[ $first == --screenshots ]]; then
  shift
  run_spec tests/screenshots.spec.js metric "$@"
elif [[ $first == tests/*.spec.js ]]; then
  shift
  run_spec "$first" imperial "$@"
else
  # Each card spec owns a fresh HA instance and creates its own overview dashboard.
  matched=0
  for spec in \
    tests/card-lighting.spec.js \
    tests/card-climate.spec.js \
    tests/card-dosing.spec.js \
    tests/card-shell.spec.js; do
    if (cd "$root/frontend" && npx playwright test "$spec" --list "$@" >/dev/null 2>&1); then
      matched=1
      run_spec "$spec" imperial "$@"
    fi
  done
  if (( matched == 0 )); then
    (cd "$root/frontend" && npx playwright test --list "$@") || true
    echo "No matching dashboard card E2E specs found." >&2
    exit 1
  fi
fi
