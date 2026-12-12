# Independent Lab serving caches (#1005)

The public Deployment serves two independent, validated per-pod cache generations. Required hostname anti-affinity separates the serving pods. The publisher is the only pod that mounts the `verdify-lab-site-cache` RWO claim, and it schedules on any worker with room for its request. Every 15 minutes it attempts to publish one `publication.tar` (the public tree, its SHA-256 manifest and the redacted publication receipt) to a separate public-generation bucket, under its writer lock (see #1959 and `deploy/k8s/SECRETS.md`). Each private origin replica checks the object with a read-only key, waiting two minutes between refresh attempts. On change it verifies the length, digest, manifest and receipt, runs the public-output scanner and only then switches the generation its nginx serves. The origin has no public route or API token. Only serving pods can reach it, and its egress is cluster DNS plus the store owner's route to the object store. The serving pods' egress permits only that origin and cluster DNS.

This preserves the existing descriptor-bound public scanner and atomic local directory exchange. Longhorn RWX exposes NFS, whose Linux client rejects rename flags required by this publisher. Changing the claim's access mode would not preserve the publication contract. The origin refills its own emptyDir cache from the store and can run independently of the publisher.

Each serving cache reads the committed manifest, copies or downloads the files into a private candidate, verifies their hashes, reads the manifest again and requires a matching receipt. The public-output scanner holds the scanned descriptors through atomic promotion. A failed transfer, changing generation, rejected file or unavailable origin leaves the previous validated tree in place. A new pod stays unready until its first successful validation.

After a successful check, the serving cache waits up to two minutes before the next normal refresh. During that wait it checks the origin receipt at 15-second intervals with a five-second request timeout. Changed bytes trigger an early refresh through the same validation path. A failed probe waits for the scheduled refresh. A failed refresh waits two minutes before retrying. When the manifest is unchanged, the cache can accept a matching new receipt without repeating the download or scan. A poll never extends the receipt's expiry.

Transfers have per-file and overall deadlines, bounded file/tree sizes and a 4Gi emptyDir limit per serving pod. The client reuses identical local bytes by copying, never hardlinking a live generation. It does not follow HTTP redirects. Containers use existing immutable images, non-root UID1000, read-only root filesystems, no capabilities and no mounted API token.

## Release and verification

The publisher Job, both origins and the serving cache clients share one image pin. Follow the [Lab content runbook](lab-content-pipeline.md#schedule-verification-and-rollback) to release or roll back the digest with the schedule. Review the full production diff, retained claim identity, worker capacity and active publisher state before syncing.

Verify the exact digest, two Ready origins and two Ready serving pods on separate nodes per pair. Serving pods should have no PVC mount, service account token or object-store credentials. Follow consecutive scheduled publications through the origin, both serving caches and the uncached public endpoint. The receipt hash and timestamps must match the same generation. The previous generation's capture must be at most 30 minutes old when the last copy switches.

## Original redundancy and origin cutover (#1005, #1959)

The original redundancy exercise replaced each serving pod in turn while polling the uncached public Lab site and publication status. The acceptance criteria were continuous HTTP 200 responses, at least one Ready endpoint and recovery of both validated copies with the retained claim intact.

The origin cutover took two releases. The first pinned the publisher image containing `lab-public-transfer.py` and set `LAB_PUBLIC_BUCKET` while the origin still read the claim. The second moved the origin to the store and dropped publisher affinity after a scheduled run committed `publication.tar`. An empty or unreadable store would have kept the replacement origin unready and left the claim attached to the old origin's node.

## Two origins (#2098)

The origin runs two replicas on different nodes and Proxmox hosts, with a PodDisruptionBudget of `maxUnavailable: 1`, so an eviction or a node drain leaves one filled origin endpoint (STD-HA-08). Each replica fills from the store on its own and turns Ready only after its first verified fill. Poll timing, validation or a failed refresh can leave replicas on different generations. The origin Service uses `sessionAffinity: ClientIP` so a serving pod reads its manifest, files and receipt from the same origin.
