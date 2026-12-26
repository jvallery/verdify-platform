# What the MCP audit log records of a call

Each authorized call leaves one `mcp_tool_call` JSON event when it ends, also when it fails or is cancelled. It holds:

- the authenticated audience and the actor: `iris`, `agent:<name>`, `agent:admin` or null;
- the tool and whether it can write. A tool with read and write actions counts as one that can write, also for a read;
- the class of the result, the duration and the transport peer.

A completed call does not say that the action it asked for succeeded.

| Event | When |
|---|---|
| `mcp_tool_call` | An allowed call has ended |
| `mcp_tool_authz_denial` | A known token asked for a tool it may not use. For a named agent it carries `agent`, its name |
| `mcp_transport_authn_denial` | A call without a known token, refused before it reaches a tool. Without any token at most one line an hour from each pod, because probes call that way every few seconds |

Tokens, arguments, results, exception texts, session ids and forwarded headers are never in it. The server writes these
events with a handler of its own, so no log level hides or doubles them.

`peer_ip` is the transport peer. A forged `CF-Connecting-IP` or `X-Forwarded-For` changes nothing.
[mcp-client-attribution.md](mcp-client-attribution.md) says how to find the client of a public call.

To read them: `kubectl -n verdify-prod logs -l app.kubernetes.io/component=mcp --since=1h --prefix | grep '"event": *"mcp_'`. There
are two replicas, and each holds only its own calls. A read-only call is enough to see that the log works.
