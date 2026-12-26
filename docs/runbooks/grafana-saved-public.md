# Public sharing of the product Grafana dashboards

The dashboards in `verdify_public/grafana_catalog.json` are shared with Grafana's own public links. The catalog holds each
link's identifier and the panels it may show; the lab site has a checked identical copy. No other dashboard and no
datasource is public, and anonymous access is off (`GF_AUTH_ANONYMOUS_ENABLED=false` in
`deploy/k8s/components/grafana/grafana.yaml`).

## One panel in a page

Grafana's public page ignores `viewPanel`. The lab site therefore uses `public-dashboards/<token>?panelId=<saved-id>`. Only the
`GET` of the public metadata goes to the API's adapter, which cuts the saved dashboard down to one panel. It takes the
panel from the same-origin `Referer`, only as a hint for the picture: without it the whole approved dashboard comes. The
queries go to Grafana's own endpoint for saved panels. The adapter passes on no SQL, cookie, `Authorization` header or
upstream address of the user.

## One panel as a picture

`/render/d-solo/<uid>/<slug>?panelId=...` goes through the cache `verdify-grafana-render-cache` to the API, which checks
the catalog, the size, the theme and the time, and then asks the renderer. Limits: two pictures and eight metadata
requests at a time in each API process, without a queue; four browser jobs in the renderer; 4 MiB, 1600 pixels and 50
seconds for a picture. The renderer's port accepts the API only and is never a public backend.

Each cache pod has its own cache. The first two requests can both be a `MISS`; compare a later `HIT` with a picture you
have already seen.

The Grafana login has a limit of 15 seconds for a query and for an idle transaction (migration 278). Restart Grafana
after a change of it, because its open connections keep the old one.

## Check

- A panel of the Home and Climate dashboards on the lab site shows data, also after another time is chosen, and as a
  picture.
- Without a sign-in, `/api/ds/query` and the datasource resources answer 401.

If a shared panel is broken, repair the shared link. Do not switch anonymous access on again: it opens every SQL query to
everybody. Migration 278 is applied; another limit is a new migration.
