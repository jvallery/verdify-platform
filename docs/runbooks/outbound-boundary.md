# What may leave the cluster: the relay and the egress of MCP and the ingestor

`verdify-outbound` (two replicas of nginx) is the only way of the product's programs to the internet. It has one service
port and passes on one thing: `GET` or `HEAD` of `/v1/forecast` to Open-Meteo. It refuses every other path and `CONNECT`.

- The upstream's name is fixed in its configuration. The caller's `Host` and forwarded headers are ignored.
- It checks the upstream's certificate and name, with `proxy_ssl_verify_depth 3`. Open-Meteo's chain is longer than
  nginx's default of 1 allows. If the relay reports `certificate chain too long`, raise the depth; never switch the check
  off.
- Its own NetworkPolicy `verdify-outbound-boundary` allows port 443 to public addresses only, so a DNS answer with a
  private address opens no way in.
- Its log holds neither the URL nor an authorization header.

**MCP** reaches the database and DNS, and not the relay ([mcp-network-boundary.md](mcp-network-boundary.md)).

**The ingestor** reaches what its policies name: the controller, the power meters, Home Assistant and its MQTT broker, the
database, the MQTT fan-out, Hermes, MCP, the cameras, the relay and the Kubernetes API for its writer Lease. There is no
rule for the internet and none for a whole network. A new destination is a change of the policy in this repository.

**Where they run.** The gateway in front of the controller's network also has a rule, by the address of the node. The
ingestor therefore runs only on the workers named in `deploy/k8s/overlays/prod/ingestor-resilience.patch.yaml`. The rule is kept
outside this repository and is widened first; only then may the list here grow. The pod's own address is not what the
gateway sees.

## Check

- Both relay pods are Ready, and the newest forecast rows are fresh.
- `scripts/k3s-smoke.sh smoke` and `device-monitor` pass: one connection to the controller, a held writer Lease.
- From the MCP pod and the ingestor pod a direct connection to a public address fails.
- After a change of the ingestor's policy: five minutes of its log without `ValidationError` or `row failed schema
  validation`.

Never open a second connection to the controller to test a path.
