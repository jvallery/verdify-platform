# The observer identity that checks MCP from outside

The audience `observer` may open the MCP protocol and list zero tools. Every call of a tool is refused. The availability
probe uses it to see that `mcp.verdify.ai` answers and signs clients in. It proves neither the tools nor the greenhouse.

The Secret is `verdify-mcp-observer`, key `token` (component `deploy/k8s/components/mcp-observer`). Its value comes from
outside this repository.

## The probe

`POST /mcp` with `Content-Type: application/json`, `Accept: application/json, text/event-stream` and this body:

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"vallery-endpoint-prober","version":"1"}}}
```

| Request | Answer |
|---|---|
| Without a token, or with a wrong one | 401 |
| With the observer's token | 200, the `initialize` result, no session id |
| `tools/list` with the observer's token | an empty list |
| `GET /` | 404. That is a path without a route and says nothing about MCP |

`/readyz` is for the cluster only and has no public route.

A new value of the token needs a restart of `verdify-mcp`, and the probe outside needs the same value.
