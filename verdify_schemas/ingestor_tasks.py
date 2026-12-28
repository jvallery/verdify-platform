"""Fixed periodic-task vocabulary and cadence/budget contract (seconds)."""

# interval, execution budget. Cancellation of database I/O has a separate 30 s
# cleanup budget; a cancelled device write still requires its normal readback.
INGESTOR_TASKS = {
    "ingestor_heartbeat": (60, 120),
    "water_flowing": (60, 120),
    "water_meter_materialize": (60, 120),
    "shelly_sync": (300, 120),
    "ha_sensor_sync": (300, 120),
    "hydro_probe_sync": (300, 270),
    "alert_monitor": (300, 120),
    "soil_saturation_status": (3600, 120),
    "setpoint_dispatch": (300, 300),
    "setpoint_confirmation": (300, 120),
    "irrigation_sync": (5, 150),
    "forecast_sync": (3600, 2100),
    "daily_summary_live": (1800, 600),
    "grow_light_daily": (86400, 120),
    "daily_review": (60, 180),
}
