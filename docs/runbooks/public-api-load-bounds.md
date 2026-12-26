# Public API load bounds

What keeps one busy client from using up the public API, the cameras or the network recorder behind them.

| Bound | Value | Where |
|---|---|---|
| API requests | 20 a second, burst 30, for each client address | `deploy/k8s/overlays/prod/traefik/` (rendered to `generated-routes.yaml`) |
| Camera paths | 2 a second, burst 6, for each client address | the same |
| API requests at the same time | 12 | the same |
| Camera frame | one fetch at a time for each camera and API process, kept for 20 seconds, at most 8 MiB | `verdify_public/camera_cache.py`, `api/main.py` |

- The limits count in each of the two `verdify-traefik` replicas for itself. They are no total for the site.
- On the tunnel's entry point a client is its `CF-Connecting-IP`, which Cloudflare sets. On the ordinary entry point a
  caller could write that header, so the limit there uses the peer's address, and all clients behind the first proxy
  share one bucket.
- The two API replicas each keep their own frame. `X-Camera-Cache` says `HIT` when the answer came from the process. A
  frame that has expired is never served as current. Callers that come during a fetch share it, and a caller that leaves
  does not end it. The height `h` does not change the frame that is fetched.
- Each real fetch writes one log line `public_camera_upstream_refresh` with the camera and the size.

## Check

1. Ask one API replica for a valid frame twice within 20 seconds: `MISS`, then `HIT`, and one refresh line in its log.
2. Send a short burst for a camera that **does not exist** until a 429 comes. That path reaches neither the recorder nor
   the database. Never use real frames as a load test.
