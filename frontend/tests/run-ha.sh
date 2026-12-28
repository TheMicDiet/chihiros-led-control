#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
config=$(mktemp -d "${TMPDIR:-/tmp}/chihiros-ha-e2e.XXXXXXXX")
container="chihiros-card-e2e-$$"
port=${HA_PORT:-8125}
image=${HA_IMAGE:-ghcr.io/home-assistant/home-assistant:2026.12.2}
cleanup() {
  if [[ ${KEEP_HA:-0} == 1 ]]; then
    echo "Home Assistant retained: container=$container config=$config port=$port"
  else
    docker rm -fv "$container" >/dev/null 2>&1 || true
    rm -f "$config/configuration.yaml" "$config/"*.png
    rmdir "$config"
  fi
}
trap cleanup EXIT

spec=tests/card.spec.js
units=imperial
if [[ ${1:-} == --screenshots ]]; then
  shift
  spec=tests/screenshots.spec.js
  units=metric
fi

# Home Assistant owns its configuration; the project integration is read-only.
cat > "$config/configuration.yaml" <<YAML
default_config:
homeassistant:
  unit_system: $units
  time_zone: UTC
YAML
docker run -d --name "$container" -p "127.0.0.1:${port}:8123" \
  -e CHIHIROS_FAKE_DEVICES=1 \
  -v /config -v "$config/configuration.yaml:/config/configuration.yaml:ro" \
  -v "$root/custom_components/chihiros:/config/custom_components/chihiros:ro" \
  "$image" >/dev/null

cd "$root/frontend"
if [[ $spec == tests/screenshots.spec.js ]]; then
  HA_PORT="$port" CHIHIROS_SCREENSHOT_DIR="$config" npx playwright test "$spec" --workers=1
  for image in overview pump pump-settings light light-periods light-curve heater co2 stirrer fan; do
    cp "$config/$image.png" "$root/docs/images/dashboard/$image.png"
  done
else
  HA_PORT="$port" npx playwright test "$spec" --workers=1 "$@"
fi
