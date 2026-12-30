# How to make or change a chart

The charts are the panels of the Grafana boards behind graphs.verdify.ai. The lab site shows some of them.
A chart only shows data: a change here never reaches the controller.

The boards are the list of charts. Most are in `grafana/dashboards/`. Weather, soil, tank water, lighting and equipment
diagnostics are in `grafana/provisioning/dashboards/json/`.

## Change a chart

1. Run `make setup` once. It makes the `.venv` that the commands use.
2. Edit the JSON file of the board. Keep its formatting, so that the diff shows only your change. An edit in
   Grafana itself cannot be saved.
3. Try a changed query with the rights of Grafana (see "What a query may read").
4. Run `.venv/bin/python scripts/gen-grafana-dashboard-cms.py`. It copies the boards into the ConfigMaps in
   `deploy/k8s/components/grafana/generated/`. Never edit those by hand. `make grafana-cm-check` says whether they
   match, and CI checks it too.
5. Run the tests of the charts:
   ```bash
   .venv/bin/python -m pytest -q tests/test_13_grafana_band_traceability.py tests/test_15_lab_site_followup.py \
     tests/test_grafana_saved_public.py
   ```
6. Commit the board and the ConfigMaps together.

A new chart gets a panel id that no other chart of its board has, and every query in it its own `refId`.
A new board needs its file name as a key in one of the ConfigMaps (`new-board.json: ""`); the script fills it in.

A merge changes Git only. The next production sync carries the boards to the cluster. Grafana looks for changed files
every 5 minutes, and a file needs about a minute to reach it. No restart is needed.

## Look at the picture

Every chart on the public list has a picture, without a browser or a login:

```bash
curl -s -o chart.png "https://graphs.verdify.ai/render/d-solo/<uid>/<uid>?panelId=<n>&theme=light&from=now-24h&to=now&width=1000&height=400"
```

- `from` is `now-6h`, `now-24h`, `now-72h`, `now-7d` or `now-30d`, and `to` is `now`. The theme is `light` or `dark`.
- The size is one of those in `deploy/k8s/components/grafana/nginx-render-cache.conf`, for example 1000 by 400. A page
  that shows a chart with another range or height needs it in that list, and a test says so.
- A picture takes 10 to 35 seconds, and the renderer stops after 45. Ask for one at a time: 429 means that it is
  busy or that you asked for too many new pictures, 422 that the chart is not on the list or a value is not allowed.
- A picture is kept for 5 minutes, so it can show the chart before your change.
- api.verdify.ai has no chart pictures: every picture comes through the shared cache.

Look at the range that the page uses and at a short one. A machine that ran for a minute shows only in a short range.

## Put a chart on the public list

Only charts on this list can be seen without a login. The list is in two identical files:

- `verdify_public/grafana_catalog.json`, for the API and the pictures;
- `site/quartz/plugins/transformers/grafana-public-shares.json`, for the lab site.

A listed board lists all its charts. So add the id of a new chart to both files, and take out the id of a deleted one.
`tests/test_grafana_saved_public.py` checks that the files are equal and match the boards. The list is part of the
images of the API and the lab site, so a new entry works after their next release.
[runbooks/grafana-saved-public.md](runbooks/grafana-saved-public.md) explains how the sharing works.

A page of the lab site gives the time range in the address of the chart (`from=…&to=…`). `scripts/check-lab-pages.py`
refuses a chart that is not on the list or that does not belong on a page.

## What a query may read

Grafana signs in as `verdify_grafana_runtime_login`. It reads views and functions that a migration gave to the role
`verdify_grafana_runtime`, and no table. Most are in the schema `verdify_grafana_runtime`, which is searched before
`public`. A chart that needs anything else needs a migration first, or it shows an error.

A query is stopped after 15 seconds, and ten run at a time. With access to the cluster, `scripts/verdify-db.sh prod`
opens psql. There, write real times instead of Grafana's `$__` macros and take on the rights of the login:

```sql
BEGIN READ ONLY;
SET LOCAL ROLE verdify_grafana_runtime_login;
SET LOCAL search_path = verdify_grafana_runtime, pg_catalog, public;
SET LOCAL statement_timeout = '15s';
-- the query
ROLLBACK;
```

Every shared chart and every query in it names the data source `verdify-tsdb`. `ci/gha/tests/test_dropped_object_readers.py`
checks this, and that no query reads something a migration dropped.

## Names and units

- A title says in plain words what the chart shows. A legend says "Outdoor Forecast", not the name of a column.
- No text on a chart names a crop.
- The description says what is measured or calculated, and what is missing.
- The unit is on the axis: °F, kPa, %, W/m², lux, $, gal. A line with another unit gets its own axis on the right and
  its unit in its name, as in "Solar (W/m²)".
- Times are in America/Denver.

## Colors

| What | Color |
|---|---|
| The band | area in `#73BF69`, 22 % opaque, without a line |
| Greenhouse, inside | `#73BF69` |
| Outdoors | `#8C8C8C`, its forecast dashed |
| Sun | area in `#FDD835` without a line, its forecast `#FFE66D` |
| Zones | south `#73BF69`, east `#2196F3`, west `#26A69A` |
| Electricity, gas, water | `#FF9800`, `#F44336`, `#2196F3` |
| Heater 1 and 2 | `#FF9800`, `#F4511E` |
| Fan 1 and 2 | `#26A69A`, `#5C6BC0` |
| Fogger | `#00ACC1` |
| Misters | south `#CE93D8`, west `#F48FB1`, center `#E040FB` |
| Stress and faults | `#EF5350` |

The panel has no background of its own (`transparent`), and a single number colors the number, not the tile.

## Lines, bars and time

- **Bars start at zero** (`axisSoftMin: 0`). The bar of a day stands at noon: `(date + time '12:00')::timestamptz`.
- **A forecast ends with the chart.** A chart that ends now must not ask for one, or the legend names a line that is
  not there. `$__timeFilter(ts)` does this. A query that joins readings and forecast ends the forecast with
  `ts > now() AND ts < LEAST(now() + interval '72 hours', $__timeTo()::timestamptz)`. For each hour take the newest
  forecast: `DISTINCT ON (…) … ORDER BY …, fetched_at DESC`.
- **Gaps.** With `spanNulls: true`, as in most charts, a line runs straight across a time without readings. The soil
  charts show the gap: `spanNulls` is false, and the query also returns the rows without a value. A query that leaves
  these rows out closes the gap again.

## The band

A chart takes the band from `v_band_curve` ("Band Low", "Band High") or, in the older charts, from `fn_band_timeline`
("Reconstructed Low", "Reconstructed High"). There is no line in the middle, because the controller acts at the edges.
`tests/test_13_grafana_band_traceability.py` holds the allowed queries. It refuses any other
source, another look of the band, and a target beside it.
[band-traceability-contract.md](band-traceability-contract.md) says what each source proves.

## Energy, gas, water and money

Daily figures come from `mv_daily_kpi`, not from `daily_summary`. Its estimates (`…_est`, `…_modeled`) need "(est)" in
the title. Accepted gallons (`quality_filtered_meter_gal` of `v_water_attribution_daily`) need `available_for_scoring`.
A day without a sound record stays empty and is not drawn as zero. `tests/test_15_lab_site_followup.py` checks this.

## Machines

A machine is a stripe at a fixed height, clear of the lines. `equipment_state` has a row only when a state changes. So
the query adds the state at the start of the window and at its end, or a machine that is on all the time has no stripe:

```sql
SELECT $__time(ts), CASE WHEN state THEN 93.0 ELSE 90.6 END AS "Vent", 90.6 AS "Vent Base" FROM (
  SELECT ts, state FROM equipment_state WHERE equipment='vent' AND $__timeFilter(ts)
  UNION ALL
  SELECT edge, state FROM unnest(ARRAY[$__timeFrom()::timestamptz, LEAST($__timeTo()::timestamptz, now())]) edge, LATERAL (
    SELECT state FROM unnest(ARRAY[edge - interval '7 days', '-infinity']) since, LATERAL (
      SELECT state FROM equipment_state WHERE equipment='vent' AND ts BETWEEN since AND edge ORDER BY ts DESC, state LIMIT 1) newest
    LIMIT 1) at_edge
) relay ORDER BY ts, state DESC
```

- Change only the machine, the two heights and the names. The test of the band checks the rest.
- "Off" is the lower height and not empty: between empty values Grafana draws dots.
- "Vent" is filled down to "Vent Base" (`fillBelowTo`), with `lineInterpolation: stepAfter` and `lineWidth: 0`. Hide it
  from the tooltip, because its value is only a height. Hide "Vent Base" from the legend too.
- A state timeline draws its last value on past now. Its value is
  `CASE WHEN ts >= now() THEN NULL WHEN state THEN 'ON' ELSE 'OFF' END`.
