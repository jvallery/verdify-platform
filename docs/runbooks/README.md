# Runbooks

In an emergency:

- [The house is cold](house-is-cold.md)
- [The controller is dead](controller-is-dead.md)

The current runbooks, and when to use each. Delivery itself is in [AGENTS.md](../../AGENTS.md).

| Runbook | Use it when |
|---|---|
| [prod-promotion.md](prod-promotion.md) | Releasing to `verdify-prod`: the image set, promotion steps, checks, rollback |
| [laptop-operator.md](laptop-operator.md) | The database queries, the full-sync procedure (section 2), exclusive-lock windows, the running firmware version (section 3) |
| [attended-convergence.md](attended-convergence.md) | `verdify-prod-dark` has many objects OutOfSync and a full sync does not converge them |
| [dashboard.md](dashboard.md) | Delivering, smoke-testing or switching off the dashboard web tier |
| [dashboard-access.md](dashboard-access.md) | Who can sign in to the dashboard, and with which role |
| [firmware-signed-artifacts.md](firmware-signed-artifacts.md) | Building, verifying, flashing and rolling back firmware; OTA password rotation |
| [k3s-operations.md](k3s-operations.md) | The operating model, the sources of truth and the manual firmware path (section 4) |
| [lab-content-pipeline.md](lab-content-pipeline.md) | The lab site publisher |
| [lab-serving-cache-redundancy.md](lab-serving-cache-redundancy.md) | The lab site's two serving caches |
| [../../deploy/k8s/descheduler/descheduler-arm.md](../../deploy/k8s/descheduler/descheduler-arm.md) | Changing or pausing the descheduler |
| [db-backup-pair-restore.md](db-backup-pair-restore.md) | The nightly logical backup, restoring a backup pair, the weekly restore drill |
| [db-data-checksums/README.md](db-data-checksums/README.md) | Turning PostgreSQL data checksums on in `verdify-db` (an attended, one-time conversion) |
| [phase4-drop-316-restore.md](phase4-drop-316-restore.md) | Restoring the objects migration 316 dropped |
| [drop-archives.md](drop-archives.md) | Writing the archive a drop migration needs; the record of every drop archive |
| [portable-stateful-recovery.md](portable-stateful-recovery.md) | Moving or recovering a stateful pod |
| [ingestor-source-spool.md](ingestor-source-spool.md) | The ingestor's source spool |
| [writer-staged-reconcile.md](writer-staged-reconcile.md) | How the ingestor converges the controller to the desired values |
| [ha-grow-light-writer-ownership.md](ha-grow-light-writer-ownership.md) | The grow-light writer through Home Assistant |
| [outbound-boundary.md](outbound-boundary.md) | The `verdify-outbound` relay and egress |
| [verdify-tokenless-routing.md](verdify-tokenless-routing.md) | The inner `verdify-traefik` tier and its file provider |
| [mcp-client-attribution.md](mcp-client-attribution.md) | How MCP events are attributed to a client |
| [public-api-load-bounds.md](public-api-load-bounds.md) | The public API's request bounds |
| [grafana-saved-public.md](grafana-saved-public.md) | Public sharing of the product Grafana dashboards |
| [planner-semantic-dependency.md](planner-semantic-dependency.md) | The reviewer's search tools and their embedding provider |
| [iris-reference-inventory.md](iris-reference-inventory.md) | Changing what Iris is told: its SOUL, the payload preflight and the playbook |
| [database-credential-rotation.md](database-credential-rotation.md) | Rotating the application database password |
| [mcp-call-audit.md](mcp-call-audit.md) | What the MCP audit log records of a call |
| [mcp-network-boundary.md](mcp-network-boundary.md) | The MCP server's ServiceAccount and egress |
| [mcp-observer-probe.md](mcp-observer-probe.md) | The `observer` identity that checks MCP from outside |
| [shelly-source-clock-consumer.md](shelly-source-clock-consumer.md) | How a power-meter sample is accepted or refused |
| [health-coverage-keys.md](health-coverage-keys.md) | Which metric shows that a workload, a job or a meter is up |
| [irrigation-feedback-bringup.md](irrigation-feedback-bringup.md) | Bringing the south soil probe and the center feedback into service |
| [derived-history-reconcile.md](derived-history-reconcile.md) | Recalculating derived history after a schema or scoring change |

Alert coverage is mapped in [../observability/alert-coverage-matrix.md](../observability/alert-coverage-matrix.md);
the rules themselves are kept outside this repository.

`band-lineage-qualification.md` records a finished qualification. The other records of finished work
(qualifications, cutovers, rehearsals, retired experiments) are at
[0c957370](https://github.com/jvallery/verdify-platform/tree/0c957370a687cc6ef35c4f1bcf89b0e0f7729870/docs/runbooks). `ARGOCD.md`,
`docs/RELEASE-CHECKLIST.md` and `docs/agents/validation-boundaries.md` were removed as second copies
of the delivery description; their last version is at
[b6c0247a](https://github.com/jvallery/verdify-platform/tree/b6c0247a5796cd74fdcac0b18207d72558f582c7).
