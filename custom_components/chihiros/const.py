"""Constants for the chihiros integration."""

import datetime

MANUFACTURER = "Chihiros"
DOMAIN = "chihiros"

# Stirrer config-entry data key holding the linked master dosing pump address.
CONF_MASTER_ADDRESS = "master_address"

# New/Smart CO2 config-entry data keys holding the linked master light and delay offset.
CONF_CO2_MASTER_ADDRESS = "co2_master_address"
CONF_CO2_DELAY_MINUTES = "co2_delay_minutes"

# Optional per-device background sync settings (disabled by default so HA never overrides vendor app edits).
CONF_PERIODIC_SYNC = "periodic_sync"
CONF_PERIODIC_SYNC_DAILY = "periodic_sync_daily"
CONF_PERIODIC_SYNC_TIME = "periodic_sync_time"
CONF_PERIODIC_SYNC_ON_STARTUP = "periodic_sync_on_startup"
CONF_PERIODIC_SYNC_ON_OUTAGE = "periodic_sync_on_outage"
CONF_PERIODIC_SYNC_MIN_OUTAGE_MINUTES = "periodic_sync_min_outage_minutes"

PERIODIC_SYNC_OFF = "off"
PERIODIC_SYNC_CLOCK = "clock"
PERIODIC_SYNC_FULL = "full"
# Legacy values from earlier PR revisions; mapped during normalization.
PERIODIC_SYNC_LEGACY_NIGHTLY = "nightly"
PERIODIC_SYNC_LEGACY_BOTH = "both"
PERIODIC_SYNC_LEGACY_ON_RECONNECT = "on_reconnect"

PERIODIC_SYNC_FLASH_OPTIONS = (PERIODIC_SYNC_OFF, PERIODIC_SYNC_CLOCK)
PERIODIC_SYNC_VOLATILE_OPTIONS = (PERIODIC_SYNC_OFF, PERIODIC_SYNC_CLOCK, PERIODIC_SYNC_FULL)

DEFAULT_PERIODIC_SYNC_DAILY = True
DEFAULT_PERIODIC_SYNC_TIME = "03:17"
DEFAULT_PERIODIC_SYNC_ON_STARTUP = True
DEFAULT_PERIODIC_SYNC_ON_OUTAGE = True
DEFAULT_PERIODIC_SYNC_MIN_OUTAGE_MINUTES = 2
PERIODIC_SYNC_MIN_OUTAGE_RANGE = (1, 1440)
# Require a real outage (not a brief Bluetooth proxy blip) before default reconnect sync.
PERIODIC_SYNC_RECONNECT_MIN_OUTAGE = datetime.timedelta(minutes=DEFAULT_PERIODIC_SYNC_MIN_OUTAGE_MINUTES)
# Bounded retry backoff when a device is reachable but a background sync fails.
PERIODIC_SYNC_RETRY_DELAYS = (
    datetime.timedelta(minutes=1),
    datetime.timedelta(minutes=5),
    datetime.timedelta(minutes=15),
)
