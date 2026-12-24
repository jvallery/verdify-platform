# Runbook: how lab.verdify.ai is published

What the site says, its pages, blocks and old addresses: [docs/design/lab-site.md](../design/lab-site.md). This runbook is about the machinery behind it.

## The way of a page

```text
deploy/k8s/lab-content/pages in Git -> ConfigMap verdify-lab-pages --+
the publisher's own schema of the database: blocks and data files ---+-> CronJob verdify-lab-publisher,
photos in the object store, prefix lab/photos -----------------------+   at minute 10 of every hour
  -> output guard -> Quartz -> output guard -> tree on the claim verdify-lab-site-cache
  -> one publication.tar in the public bucket
  -> private origin -> serving caches -> nginx -> lab.verdify.ai
```

`scripts/lab-publish-k3s.sh` is the whole run. It only reads its three sources. The upload at the end is its only one, so a run that fails before it leaves the site published last as it is. How the bundle reaches the web servers: [serving caches](lab-serving-cache-redundancy.md). The web servers need neither the publisher nor the store: they keep the last tree they have checked.

## Time

- The tables behind the publisher's views are refreshed at :02 and :32. The job may read the database **from :10 to :31 and from :40 to :01**. Outside of that it ends quietly: exit code 0, `class=database_window_closed` in the log and in the receipt, nothing uploaded. Once the last publication is more than six hours old, such a run fails instead (exit code 3), and the alert on failed jobs tells the operator.
- A normal run takes less than three minutes, and within three more the web servers have the new site. So a merged sentence is on the site within 70 minutes.
- A publication is valid for three hours from the start of its run. One lost run does no harm. An expired site stays up; only its receipt says that it is old.

## Is it all right?

```bash
kubectl -n verdify-prod get cronjob verdify-lab-publisher
kubectl -n verdify-prod get jobs --sort-by=.metadata.creationTimestamp | grep lab-publisher
kubectl -n verdify-prod logs job/<job> --all-containers=true
curl -fsS https://lab.verdify.ai/_publication-status.json
```

A good run ends with `Lab publish complete seconds=...`. Without that line look for `Lab publish ended class=...`. A quiet end is a successful Job too, so a green Job alone does not prove a publication: the receipt does.

`/_publication-status.json` is the receipt of the site that has answered. `last_success.at_utc` is the end of its build, `fresh_until_utc` is three hours after the start of its run, and `last_success.public_sha256` has to be the same as `served_public_sha256`. A later run that failed does not show there, only in the log of its Job.

## When a run fails

| Class | What to look at |
|---|---|
| `database_window_closed` | The run started late, or by hand at the wrong time. The next one comes within the hour. When the Job fails with it, no run has published for six hours: see why they start late |
| `active_cache_contention` (exit code 75) | Another run or `prepare-lab-cache` holds the lock. A lock file that nobody holds does not block |
| `data_files`, `numbers` | A query failed, or a page has a block that `lab-numbers.py` does not know. The lines above name it |
| `photo_missing` | The store does not have a photo that a page names. The log lists the names |
| `photos_timeout`, `photos_dns`, `photos_credentials_permission`, `photos_unavailable` | The store. Two attempts have failed |
| `source_guard` | The output guard refuses a page, a number or a data file |
| `build_or_output_guard` | Quartz failed, or the guard refuses the built site |
| `invalid_receipt`, `public_generation_configuration`, `public_generation_upload` | The bundle or its upload. The web servers still have the last one |
| `receipt_commit` | The upload may have arrived although the run failed. The next run settles it; never replay a receipt |

The Job is not tried again (`backoffLimit: 0`): two exports at once have exhausted the database's memory before. A pod that a node drain or a more important pod pushes off is no failure; the Job starts a new one.

If no container starts, the ConfigMap `verdify-lab-pages` is missing. A small Argo CD Application, maintained outside this repository, delivers it.

If the container `wait-for-db` has failed, the database did not answer for 90 seconds. Such a run has no class and has changed nothing. A few lines `no response` in that container are normal: every new pod is refused for its first seconds.

## Run it by hand

Not outside the two windows above, because then it publishes nothing.

```bash
job="verdify-lab-publisher-manual-$(date +%s)"
kubectl -n verdify-prod create job --from=cronjob/verdify-lab-publisher "$job"
kubectl -n verdify-prod wait --for=condition=complete --timeout=35m "job/$job"
kubectl -n verdify-prod logs "job/$job" --all-containers=true
```

Never edit the claim or a running pod.

## Photos

The files are in the prefix `lab/photos` of the publisher's bucket, and `deploy/k8s/lab-content/photos.yaml` lists each with its size and SHA-256. The job copies a file only if a page or the head of the site (the share picture) names it.

- **Add or replace one.** Upload the file, compare its SHA-256 with the list, then merge the page. A page whose photo is not in the store stops the publication.
- **Withdraw one.** First take it out of the page and the list, merge, and wait until the site is published without it. Then delete the file in the store. The other way round every run fails, and the old site with the photo stays up.

## Release and way back

The script, the site and the numbers are in the publisher's image; the schedule, the volume and the redirects are in `deploy/k8s/components/lab-site/`. Change both in one production release: after the merge wait until the pull request from `estate-ci/pin-host-images` has the new `verdify-lab-publisher-k3s` digest, and release as [prod-promotion.md](prod-promotion.md) says. The same digest runs in the origin and the serving caches, so its change also restarts the web servers one by one, and with that they read the new redirects.

To go back, restore the digest and the manifests that ran with it in one commit, then sync. Old and new servers accept each other's bundle.
