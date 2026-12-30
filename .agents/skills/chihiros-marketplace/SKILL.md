---
name: chihiros-marketplace
description: Keep Chihiros aligned with Home Assistant Marketplace (HACS) requirements and review candidate releases, branches, or diffs. Use when changing Home Assistant integration metadata, manifest.json, hacs.json, discovery matchers, translations, dependencies, HTTP/WebSocket/repairs surfaces, the bundled dashboard card, CI/release workflows, or when auditing Marketplace readiness, HACS/Hassfest failures, and device-write safety.
---

# Chihiros Marketplace Alignment

Keep `TheMicDiet/chihiros-led-control` aligned with [Home Assistant Marketplace catalog](https://contributors.home-assistant.io/marketplace/guides/catalog/) and [validation](https://contributors.home-assistant.io/marketplace/reference/validation/) rules. Treat the [Core quality scale](https://contributors.home-assistant.io/core/quality-scale/) as optional reference only, not a gate.

## 1. Run deterministic checks first

Always run [scripts/check_marketplace.py](scripts/check_marketplace.py) before manual review or after integration/card/workflow edits (pass `--github` when `gh` and network access are available):

```sh
python3 .agents/skills/chihiros-marketplace/scripts/check_marketplace.py
uv --cache-dir .uv-cache run --group test pytest tests/test_manifest_requirements.py tests/test_manifest_model_codes.py tests/test_translations.py
uv --cache-dir .uv-cache run --group ha-test pytest tests/test_ha_audit_led.py tests/test_ha_audit_dosing.py tests/test_ha_audit_co2.py tests/test_ha_audit_fan_heater.py tests/test_ha_audit_platforms.py tests/test_ha_audit_services.py
npm --prefix frontend run check
```

## 2. Repo-specific traps (manual judgment)

Only check what the scripts and CI do not cover:

- **No `strings.json`:** English intentionally lives in `custom_components/chihiros/translations/en.json` and English service text in `services.yaml`. Do not add or flag a missing `strings.json`.
- **Release ↔ CI mapping:** `.github/workflows/validation.yaml` (`HA Validation`) does not run on tag pushes; `.github/workflows/release.yaml` tags `v<version>` on `head_sha` after `HA Validation` passes on `main`. Verify the `main` push run for that exact commit.
- **HA version floor:** Verify any newly used HA APIs against the minimum version in `hacs.json`, not just latest HA.
- **Chihiros HA surfaces:**
  - `custom_components/chihiros/frontend.py`: `ChihirosCardAsset` reads `chihiros-card.js` synchronously at import time (`_card_version`); keep `ws_device_entities` (`chihiros/device_entities`) scoped to Chihiros devices.
  - `custom_components/chihiros/repairs.py` / `calibration_flow.py`: dosing calibration runs as a `RepairsFlow`—check issue cleanup and missing/unloaded entry handling.
  - Cross-entry links (`CONF_MASTER_ADDRESS` pump↔stirrer, `CONF_CO2_MASTER_ADDRESS` light↔CO₂) across `OptionsFlowWithReload`, unload, and removal.
- **BLE write-safety hotspots** (apply canonical rules from `docs/architecture.md` and `CONTRIBUTING.md`):
  - Check sibling callers/families, UI reachability of paired actions named in `ServiceValidationError`, and stale pre-upgrade entities in the registry.
  - High-risk areas: VIVID III fan restore, paired heater/stirrer/fan settings, unsupported stirrer channels, and dosing pump schedule saves clobbering interrupt compensation.

## 3. Review rules and boundaries

- Default to read-only when reviewing. Record the exact tag/commit (or branch/diff) and whether it is released; mark unqueried GitHub/CI checks as unverified rather than inferring them locally.
- Report findings with `file:line`, trigger, impact, and class-wide fix. Separate source inspection, CI, simulated BLE, and real hardware evidence—never claim hardware validation from simulation.
- Follow the [Open Home Foundation AI policy](https://contributors.home-assistant.io/start/ai-policy/): report facts and CI links locally; do not open external catalog PRs, tag maintainers, or draft/post replies to them.
- Never rename the `chihiros` domain during a review or hand-edit `custom_components/chihiros/www/chihiros-card.js`.
