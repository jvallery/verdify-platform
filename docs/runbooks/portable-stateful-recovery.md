# Portable stateful recovery (#218)

> **No node operations from this runbook.** Never cordon, drain or restart k3s on a
> node from here, drills included. A step below that needs a node made unschedulable
> is done with the cluster's own planned-maintenance tool (outside this repository),
> one node at a time and CNPG-aware, which holds the
> `kube-system/k3s-planned-maintenance` Lease while it works. This runbook covers only the
> pod-scope steps: Pod replacement, rollout and verification.

Production keeps one TimescaleDB writer and existing Longhorn claims. DB,
Grafana and Hermes can schedule on any Linux non-control-plane worker
(`agentfleet.vallery.net/control-plane=false`) advertising
`storage.vallery.net/longhorn-attach=true`; node8 stays out through its
untolerated `dedicated=frigate` taint. Source no longer pins hostnames.
The ingestor's image, Pod template and existing ESP32 connection are unchanged.

Before each attended operation, record fresh workload/claim UIDs, healthy volume
replicas and backup custody, node pressure and allocatable/request headroom,
current source/render and the single ingestor Pod/socket/Lease. Reserve a quiet
window. A database interruption temporarily affects API and planner operations;
firmware remains autonomous, and the ingestor spools while DB is unavailable.

The DB uses server-side apply to replace the old atomic selector owned by
`kubectl-patch`. Dry-run with the actual Argo manager must remove the hostname
and change no other DB spec field. Preserve storage-template ignores. Normal
non-pruning, selector-free Argo sync runs all hooks. Do not promote build-candidate
images as part of this manifest-only change. Verify the complete pending diff.

For the node7 exclusion drill, request a hold of node7 from the maintenance queue
(the Lease path above) for the attended window; do not cordon it from this lane.
The first selector rollout can be the relocation proof: record the old DB UID
and last successful read, confirm a new DB Pod on an eligible different worker,
and measure failed-read interval and Ready/readback recovery. Do not delete a
second healthy Pod merely to repeat that same transition. The maintenance
queue releases its own hold; preserve any pre-existing hold. Verify no ingestor
rollout, restart or socket replacement occurred.

After reattach, verify the same PVC/volume/database system identity and schema
ledger, pre-existing immutable row witnesses, fresh telemetry, API readiness and
public health. Record observed recovery time, not an unmeasured HA guarantee.
Verify Grafana and Hermes ready with the same images/claims and a successful
public Grafana response and gateway readiness. On failure, tell the maintenance
queue so it releases its hold; do not uncordon from this lane.

If relocation fails, stop expansion. Preserve failed Pod/events and exact
volume identity. Restore only the prior selector from the preimage via the
owning source/attended path; never recreate claims, change replica policy, force
storage detach, or restart the ingestor to make the test pass. A stale telemetry
probe during a real DB outage must not be relabeled healthy.

Residual failure domains: database process and RWO attachment are still
singletons; Longhorn replicas do not provide PostgreSQL active-active service.
Replicas share the estate/cluster and depend on storage and network health.
NAS-backed dump custody and offsite backups have separate availability and
restore-time limits. This change adds scheduling recovery, not a CNPG cutover,
zero RPO, a full disaster restore, or physical controller qualification.

## Lab cache origin and host-loss boundaries (#1076)

The private lab-cache origin uses Recreate on the existing
`verdify-lab-site-cache` RWO claim. Both origin and publisher carry
`verdify.ai/lab-cache-cohort=portable-rwo` and required same-host cohort
affinity. This prevents a surge replacement from waiting indefinitely beside
an origin on a cordoned node, and keeps a replacement with an active publisher
that still holds the attachment. Public serving caches retain their last
validated generation during origin interruption; a new serving replica needs
an origin refresh before becoming Ready.

Qualify the normal template rollout first. Any further node hold requires Jason's approval for that window and runs
through the maintenance queue under the Lease. For an attended relocation, wait for every active publisher to
finish, record the origin/claim UID and current node, and once the queue reports that node held, replace only the origin
Pod with a UID precondition. Do not touch another workload.
Require a Ready origin on another eligible worker within ten minutes, no
attach failure lasting over two minutes, and successful serving-cache refresh.
Hand the node back to the maintenance queue even if verification fails.
If a scheduled publisher joins the cohort, let it finish rather than force
volume detach or interrupt its export.

On 2026-10-25, DB/Grafana/Hermes are eligible on node4 (oro) and node5 (opal);
control-plane nodes remain cordoned and GPU reservations are unchanged. The
lab cohort has no general-worker selector and can use untainted eligible
workers with its RWO/affinity constraints. Read current node labels, taints,
requests, working sets and volume replicas before every operation.

`verdify-db` is a single-writer database by design (a recorded singleton). The
reason: one TimescaleDB primary owns one ReadWriteOnce volume. Longhorn replicas
are block copies of that volume, not a second database that can take writes, so
after a host loss the same pod returns on another host once the volume is released.

Unplanned host loss, measured 2026-12-01 in the #1545 isolated drill on Kubernetes
v1.36.6+k3s1 and Longhorn v1.12.2:
- Setup: a scratch TimescaleDB StatefulSet (PostgreSQL 16.15, TimescaleDB 2.29.2,
  7.6 GB) was restored from the newest dump pair on a disposable worker VM, in a
  disposable namespace. A heartbeat writer on another host inserted one row a second.
- Fault and release: the VM was hard powered off, fenced, and released with the
  out-of-service taint (the storage owner's fenced-release procedure).
- Recovery: the pod came back on a different physical host with the same claim.
- RTO 87.7 s on Kubernetes v1.36.6+k3s1 and Longhorn v1.12.2, from power-off
  to the first heartbeat write after recovery. The taint was set at +17.5 s and
  the replacement was Ready at +83.6 s; PostgreSQL crash recovery took 0.8 s.
- Achieved RPO 0 s on the same versions: the last heartbeat acknowledged
  before power-off was in the recovered table.
- The drill fenced as soon as the VM was off. On a real host loss the automatic
  fence first waits 90 s for the node to count as lost and then confirms the stop,
  so expect an RTO of about 3 to 4 minutes.
The #218 DB planned relocation measured 43.9 seconds between successful reads.
That measurement is not an unplanned-host-loss RTO or a lab-origin recovery
measurement. After an unplanned loss of an active RWO host, the volume is released
only by the fence: a confirmed power-off, then the out-of-service taint
(storage-infra#714's supported path; automatic for a lost worker whose host
answers, otherwise an operator step).
Do not infer automatic PostgreSQL failover from Longhorn replicas, force a
volume detach, or reuse a planned-move interval as an outage guarantee.
Scheduling/rollout warning coverage and its loaded-rule receipt belong to
monitoring-stack; link the deployed rule names in the #1076 acceptance receipt.

### October 25 qualification scope

The first Recreate template rollout completed at product revision `bf86663e`.
The later node5 window replaced the origin Pod by UID; after one unscheduled
replacement was retained and retried, the origin became Ready on node7 in
186.7 seconds. Node5 was uncordoned at 11:33:09 UTC. Both serving caches stayed
available, and the next natural publisher completed on node7. This proves
operator-assisted Pod replacement; it is not a Deployment template rollout
while the old host is cordoned. Keep that exact acceptance clause open until
a separately approved window tests it.

The `verdify.ai/placement-verification` Pod-template annotation provides the
reviewable origin-only template change for that final window. Complete CI and
review the full production diff before requesting the node hold from the
maintenance queue, wait for an idle publisher, then perform the normal
selector-free non-pruning sync. Preserve failed attempts and hand the node back
to the queue. Do not restart
the ingestor, create a controller connection or force-detach a volume.
