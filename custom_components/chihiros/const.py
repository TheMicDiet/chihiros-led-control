"""Constants for the chihiros integration."""

import datetime

MANUFACTURER = "Chihiros"
DOMAIN = "chihiros"

# Stirrer config-entry data key holding the linked master dosing pump address.
CONF_MASTER_ADDRESS = "master_address"

# New/Smart CO2 config-entry data keys holding the linked master light and delay offset.
CONF_CO2_MASTER_ADDRESS = "co2_master_address"
CONF_CO2_DELAY_MINUTES = "co2_delay_minutes"

# Optional per-device background re-sync mode (defaults to off so HA never overrides Vendor app edits).
CONF_PERIODIC_SYNC = "periodic_sync"
PERIODIC_SYNC_OFF = "off"
PERIODIC_SYNC_NIGHTLY = "nightly"
PERIODIC_SYNC_ON_RECONNECT = "on_reconnect"
PERIODIC_SYNC_BOTH = "both"
PERIODIC_SYNC_OPTIONS = (
    PERIODIC_SYNC_OFF,
    PERIODIC_SYNC_NIGHTLY,
    PERIODIC_SYNC_ON_RECONNECT,
    PERIODIC_SYNC_BOTH,
)
PERIODIC_SYNC_NIGHTLY_OPTIONS = (PERIODIC_SYNC_OFF, PERIODIC_SYNC_NIGHTLY)
# Require a real outage (not a brief Bluetooth proxy blip) before reconnect replay.
PERIODIC_SYNC_RECONNECT_MIN_OUTAGE = datetime.timedelta(minutes=2)
