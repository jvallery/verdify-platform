# Which client made an MCP call

Each tool call leaves one `mcp_tool_call` event with its transport peer ([mcp-call-audit.md](mcp-call-audit.md)). For a
call through the public address the peer is this repository's own proxy, so the client is found by joining the event to
the proxy's access log. Forwarded headers never replace the peer or the audience.

## The path

`Cloudflare -> cloudflared -> the tunnel's listener -> verdify-mcp-tunnel-forward -> verdify-traefik:81 (8001) -> verdify-t2-mcp-tunnel-0@file -> verdify-mcp:8000`

The first hops, up to `verdify-mcp-tunnel-forward`, are kept outside this repository. Port 8001 of `verdify-traefik`
accepts only the shared proxy, and only the MCP host and path. The ordinary route to MCP removes `CF-Connecting-IP` and
`CF-Ray`. A caller inside the cluster can still send its own `CF-Ray` to MCP directly; that does not make it an external
call.

## What the logs hold

- **Access log of `verdify-traefik`** (JSON): time, duration, `ClientHost`, host, method, router, entry point and status,
  and the headers `CF-Connecting-IP` and `CF-Ray`. Everything else is dropped. The path is left out on purpose, because
  Traefik puts the query string into it. `ClientHost` can come from a forwarded header: it is context, never proof.
- **MCP event:** `edge_request_id_claim` holds a well-formed `CF-Ray`, and nothing when the value is doubled, malformed or
  too long. It changes neither `peer_ip`, `client_ip_source` nor the authorization.

## When a call counts as attributed

All three must hold:

1. The access record has `entryPointName="verdify-tunnel"`, `RouterName="verdify-t2-mcp-tunnel-0@file"` and
   `RequestHost="mcp.verdify.ai"`. Its `CF-Connecting-IP` is then the client. On any other router the header is untrusted.
2. Its `CF-Ray` equals the event's `edge_request_id_claim`, the event's `peer_ip` is the address of the very pod that
   wrote the access record, and `client_ip_source` is `transport_peer`. A caller inside that copies a Ray fails here.
3. The two lie in the same short time, and audience, tool, status and result fit. One HTTP request can hold several tool
   calls, so do not expect one event for each request.

An address is a connection, not a person.

References: [Cloudflare headers](https://developers.cloudflare.com/fundamentals/reference/http-headers/),
[Traefik access logs](https://doc.traefik.io/traefik/reference/install-configuration/observability/logs-and-accesslogs/).
