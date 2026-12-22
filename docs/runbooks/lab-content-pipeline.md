# Runbook: Quartz content -> lab.verdify.ai

Quartz under `site/` is the only supported Lab generator. The production
publisher starts at :10, :25, :40 and :55. It builds the S3-backed content,
validates it on the `verdify-lab-site-cache` PVC and commits one public bundle.
Independent serving caches mirror the validated generation through a private
origin. Their last validated tree remains available during origin recovery. See [serving cache redundancy](lab-serving-cache-redundancy.md)
for delivery and failure verification.

## Fast status

```bash
kubectl -n verdify-prod get cronjob verdify-lab-publisher
kubectl -n verdify-prod get jobs --sort-by=.metadata.creationTimestamp | tail
kubectl -n verdify-prod logs job/<latest-successful-job> --all-containers=true
curl -fsSI https://lab.verdify.ai/
curl -fsS https://lab.verdify.ai/ | rg 'sidebar left|grafana-embed|Verdify.*Lab'
curl -fsS https://lab.verdify.ai/_publication-status.json
```

A healthy completion includes `rebuild complete`, a non-zero Quartz page count,
`public-output guard: clean`, S3 delta summaries, and
`k3s lab publish complete`.

`/_publication-status.json` is the uncached receipt for the generation
that answered the request. It can still show a successful attempt while a
later attempt is running or has failed. Check the Job condition and logs
alongside the public receipt. Each Job records `phase=source_capture epoch=`
in UTC seconds immediately before listing and syncing source content.
`last_success.at_utc` is when the publisher sealed the candidate receipt
after all three delta uploads. `fresh_until_utc` is **source capture plus
1,800 seconds**, including build time, upload and cache propagation.
The receipt also carries the source identity and content hashes.
`last_success.public_sha256` must match `served_public_sha256`. Missing,
expired or mismatched receipts are stale even when the Job succeeded.

The local receipt records the latest attempt. The private state mirror
captures the running attempt and previous success before the publisher
packages the new receipt outside the mirrored tree. Only an acknowledged
PUT of the whole bundle advances local success. A failed upload leaves
the prior successful hash and expiry unchanged. The mirror may still say
`running` after an interrupted attempt or successful PUT. If acknowledgment
is lost or saving the local receipt fails after the PUT, publication may
have reached the store. Check the generation actually served and let the
next scheduled publisher reconcile. Never replay a staged receipt.

Failures use fixed classes including `source_list_credentials_permission`,
`source_sync_timeout`, `generator_or_build_failure`, `public_upload_unavailable`,
`state_upload_unavailable`, `public_generation_upload` and `receipt_commit`.
A `partial_transfer` class means the tool finished with failed objects.
The Job logs their count and up to 20 keys relative to their tree, with
endpoint and bucket omitted.

Source and delta transfers get up to two five-minute attempts. The final
bundle upload has one invocation and a six-minute limit. The Job deadline
bounds the entire run. A cache initializer or another publisher holding the shared
kernel lock yields `active_cache_contention` and exit 75; it records
`last_contention_at_utc` without advancing `last_success` or declaring a corrupt
cache. A leftover lock *file* with no holder does not block publication. S3
errors do not fall back to cached source as though the refresh succeeded; the
validated served site remains available while the failure is reported.

Measured on 2026-12-06: with the publisher's object-store key denied on its
bucket, one publisher Job ended with `source_list_credentials_permission` (its
state mirror then failed with `unavailable`), while the lab site answered 200 on
every request made every 3 s through the run. With access restored, the next
scheduled run that was placed in time completed. The site serves its last validated tree
without the bucket; only publication waits for it.

Upload staging must use independent files, not hardlinks to the validated public
tree. A killed uploader cannot run its cleanup; a surviving hardlink makes the
next warm-cache scan correctly reject that shared inode. The delta uploader
therefore copies only changed files. Budget an extra copy of the changed bytes
(at worst one public tree), in addition to the served and build trees; a full
tree is currently about 450 MiB within the existing 5 GiB cache claim.

If an older upload already left hardlink findings, retain the failed upload
directory and scanner report. A qualified recovery holds the existing shared
cache lock, proves each exact public path and its staging alias have the expected
inode, size and SHA-256, and replaces only that public pathname with an
independent byte-identical file. Keep the staging alias as recovery custody;
do not delete payloads, weaken the hardlink guard or change publication
receipts. Rescan the complete public tree, then require a genuine scheduled
publication and fresh hash-matching receipts on both serving caches. This
bounded incident repair needs an exact reviewed target list; it is not a general
permission to edit a running cache.

## Schedule, verification and rollback

The old half-hour cadence used the entire freshness budget before a new
build could finish. A quarter-hour cadence leaves 15 minutes for delivery
when captures are evenly spaced. It doubles the scheduled runs to 96 per
day. Slow placement and cache refresh can still produce a gap. A missed
or failed run must expire normally. Keep `Forbid`, the 30-second start
deadline, zero Job retries and the exclusive publisher lock. A pod that a node
drain or a more important pod pushes off is not a failure: the Job starts a new
one within the same deadline. The 835-second
Job deadline includes startup and leaves time for termination before
the next tick. A slow run can hit this limit. At the full 835 seconds
plus a 30-second scheduling delay, a previous capture at the prior tick
has just 35 seconds left for cache propagation. Origin polling alone can
exceed that margin. Serving caches check for a changed receipt every 15
seconds between successful refreshes. Validation and transfer still take
time, so measure the full path.

The database refresh starts at :02 and :32. Database generators can run
from :10 until :31 and from :40 until :01. The cutoff stays fixed at
source capture, even across a delayed sync. This leaves one minute for
the client kill interval and a final 45-second database statement.
Keep the server limit in both the Job's `PGOPTIONS` for psql and
`scripts/lab_publisher_db.py` for asyncpg, which needs explicit startup
settings. Local validation and rebuilding can continue through refresh.

**Keep the new schedule and publisher image together.** After the source
merge, wait for its Lab publisher build and verify the digest. Merge a
digest-only update to the `verdify-lab-publisher-k3s` entry in the production
kustomization. Only then run the manual sync. Review the full production
diff and use the exact pin commit for the whole `verdify-prod-dark` sync,
with pruning off and no resource list. Verify Synced and Healthy, run the
[production smoke checks](prod-promotion.md) and confirm the new image on
the publisher, both origins and the cache clients.

For consecutive Jobs, compare both serving receipts and the public
response with the committed hash and UTC stamps. Record the time
each copy switches. Subtract the previous generation's capture time
from the latest switch time and require at most 1,800 seconds. Check for
missed ticks, publisher failures and overlap with the database refresh.
A single fresh sample cannot prove continuous coverage.

To roll back, restore the previous schedule, deadline and image pin in a
single reviewed change. Repeat the whole manual sync and smoke checks.
Keep both stores and the cache claim intact. Verify that the previous schedule resumes, check the next
generation on both serving copies and expect the earlier freshness gap.

## Force a content refresh

Do not edit the PVC or running pod. Create a one-off Job from the committed
CronJob template so it uses the same image, environment, Secret references,
lock, and validation path:

```bash
job="verdify-lab-publisher-manual-$(date +%s)"
kubectl -n verdify-prod create job --from=cronjob/verdify-lab-publisher "$job"
kubectl -n verdify-prod wait --for=condition=complete --timeout=20m "job/$job"
kubectl -n verdify-prod logs "job/$job" --all-containers=true
```

This is an operational execution of committed desired state, not an alternate
publishing path. If it fails, inspect the logs; the last known-good public tree
remains served.

## Source and generated content

- Hand-authored/generated source is durable under the configured S3
  `lab/content` prefix.
- Repo-owned generator and theme code is under `site/` and `scripts/`.
- `plans/YYYY-MM-DD.md`, forecast, lessons, AI tunables, zone pages, evidence,
  and public datasets are generator-owned; change their generators rather than
  editing generated output.
- `/work/publisher/public` and S3 `lab/public` are build artifacts.

## Deployment changes

Change `deploy/k8s/components/lab-site/` or the prod overlay, run the targeted
tests and Kustomize render in `docs/site-publishing-pipeline.md`, commit/push,
then sync `verdify-prod-dark`. Do not route production to a baked frontend as a
fallback.

The retired `verdify-site-legacy` image workflow, GHCR Lab image, alternate
generator, and Lab stage host are historical only. Recover them from Git history
for forensic comparison, not for publication.
