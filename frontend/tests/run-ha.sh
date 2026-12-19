#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
config=$(mktemp -d "${TMPDIR:-/tmp}/chihiros-ha-e2e.XXXXXXXX")
container="chihiros-card-e2e-$$"
image=${HA_IMAGE:-ghcr.io/home-assistant/home-assistant:2026.6.3}
cleanup() {
  if [[ ${KEEP_HA:-0} == 1 ]]; then
    echo "Home Assistant retained: container=$container config=$config port=8125"
  else
    docker rm -fv "$container" >/dev/null 2>&1 || true
    rm -f "$config/configuration.yaml"
    rmdir "$config"
  fi
}
trap cleanup EXIT

# Home Assistant owns its configuration; the project integration is read-only.
cat > "$config/configuration.yaml" <<'YAML'
default_config:
homeassistant:
  unit_system: imperial
YAML
docker run -d --name "$container" -p 127.0.0.1:8125:8123 \
  -e CHIHIROS_FAKE_DEVICES=1 \
  -v /config -v "$config/configuration.yaml:/config/configuration.yaml:ro" \
  -v "$root/custom_components/chihiros:/config/custom_components/chihiros:ro" \
  "$image" >/dev/null

cd "$root/frontend"
npx playwright test tests/card.spec.js --workers=1 "$@"
