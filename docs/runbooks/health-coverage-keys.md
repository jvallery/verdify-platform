# Health coverage keys

Which metric shows that a part of Verdify is up. The rules that read these metrics are kept outside this repository; which alert rings is in [../observability/alerts.md](../observability/alerts.md).

## Workload availability

Use `kube_deployment_status_replicas_available{namespace="verdify-prod",deployment="NAME"}`, one rule condition for each Deployment. A rule must catch both zero available replicas and a series that is absent: an `absent()` over a regular expression does not notice one missing member. An HTTP probe of a public endpoint does not cover an internal broker or worker, such as `verdify-mqtt` or `verdify-hermes-iris`.

## Scheduled work

Use `kube_cronjob_status_last_successful_time{namespace="NAMESPACE",cronjob="NAME"}`, with the schedule, the time zone, the deadline and the suspend flag read from the live CronJob before you choose a threshold. A failed Job must stop counting once a newer scheduled run succeeds.

## Home Assistant inputs after VD-48

Home Assistant keeps two reads, both in the ingestor's `ha_sensor_sync` task (every 300 s): the Lutron readback (`equipment_state.grow_light_main` and `grow_light_grow`, one row per poll) and the Frigate occupancy sensor (`system_state` occupancy rows with `occupancy_source = ha_sensor_sync`). The controller's own grow-light switches record `grow_light_main_intent` and `grow_light_grow_intent`.

The hydroponic readings (`climate.hydro_*`) do not come from Home Assistant: the ingestor's task `hydro_probe_sync` reads the YINMIK meter directly.

Outdoor weather comes only from the ESP32 Tempest UDP listener over the native API (`climate.outdoor_temp_f` and the other `tempest_*` routes in `ingestor/entity_map.py`), so its freshness follows the 60 s climate flush. These HA-only columns stop updating and stay empty: `wind_speed_avg_mph`, `wind_direction_avg_deg`, `feels_like_f`, `wet_bulb_temp_f`, `vapor_pressure_inhg`, `air_density_kg_m3` and `precip_intensity_in_h`. The `sensor_registry` rows `climate.feels_like_f` and `climate.wet_bulb_temp_f` were still active at the change, so they read stale in `v_sensor_staleness` until they are deactivated.

The ingestor's device policy (`deploy/k8s/SECRETS.md`, "Device endpoints") admits Home Assistant on TCP 8123 (REST) and TCP 1883 (its MQTT broker, for the #1370 Frigate occupancy subscriber).

## Shelly meters

Each of the two meters has a controller-presence series and an address-probe series, and each must be alerted on. A listener that answers, or a meter that is present on the network, does not prove that channel samples are fresh: that is what [shelly-source-clock-consumer.md](shelly-source-clock-consumer.md) decides.
