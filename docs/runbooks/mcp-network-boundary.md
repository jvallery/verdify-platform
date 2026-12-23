# MCP runtime isolation (#1011)

The MCP Deployment uses the dedicated `verdify-mcp` ServiceAccount. Both the account and Pod disable token automount; no Role, RoleBinding, token Secret or Kubernetes permission is added. Existing application credentials and image-pull references remain unchanged.

`verdify-mcp-egress` selects only MCP Pods. It permits TCP/UDP53 to the current CoreDNS selector in kube-system and TCP5432 to this namespace's database Pods, and nothing else: no Internet, ingress, pod-CIDR, LAN/NAS, device-VLAN or API-server path. The deployed tools read and write the database only; the last other destination, the embedding model of the search tools, left with them (#2199). Kubernetes loopback/host exceptions still follow the CNI's semantics; source tests are not proof of packet enforcement.

Validation includes a rendered additive-policy guard, dedicated account/no-token/no-binding checks, and a security-negative destination matrix (`tests/test_mcp_egress_boundary.py`). Live acceptance must verify actual tokenless Pods, exact policy/selector readback, DB-backed calls through the authenticated MCP transport and denied public/LAN/NAS/device/API connections. No physical setpoint is required as a probe.
