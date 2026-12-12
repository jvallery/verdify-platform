# Lab static-site publishing

`lab.verdify.ai` has one static-site generator: Quartz under `site/`. There is
no second generator, canary site, or content-bearing serving image.

## Data flow

```text
S3 lab/content
  -> verdify-lab-publisher CronJob (every 15 minutes)
  -> generators + public-output guard
  -> Quartz build into a staged tree
  -> atomic install at PVC /work/publisher/public
  -> S3 lab/content + lab/public + lab/state delta sync
  -> single public bundle with validated manifest and receipt
  -> private origin and independent nginx serving caches
  -> verdify-lab Service
  -> exact Traefik Host(lab.verdify.ai|labs.verdify.ai) route
  -> shared Traefik / Cloudflare tunnel
```

The publisher implementation is `scripts/lab-publish-k3s.sh`,
`scripts/publish-site-content.sh`, and `scripts/rebuild-site.sh`. Its image is
built from `scripts/Dockerfile.lab-publisher` and pinned by digest in the prod
overlay. The workload and cache contract live in
`deploy/k8s/components/lab-site/`.

The publisher init container checks the private cache layout and validates
the existing tree. Each serving pod refills its own cache from the private
origin. Its generic nginx image contains no fallback Lab site.

## Content freshness and safety

The publisher holds the shared cache lock throughout these steps.

1. Sync source content from S3.
2. Regenerate plans, lessons, tunables, evidence, zone pages and public data.
3. Scan the source tree with the public-output privacy guard.
4. Build Quartz into a staged directory.
5. Validate the built tree and atomically exchange the local directory.
6. Upload changed content, public and state objects to S3.
7. Publish a single public bundle and commit local success after acknowledgment.

The publisher starts the 30-minute freshness clock before the source sync.
Each serving cache keeps its last validated generation on failure. See the
[Lab content runbook](runbooks/lab-content-pipeline.md) for timing,
failure checks and rollback.

## Required validation

For source changes:

```bash
.venv/bin/pytest -q tests/test_lab_publish_k3s_guard.py \
  tests/test_15_lab_site_followup.py
kustomize build deploy/k8s/overlays/prod >/dev/null
```

For a live rollout, also verify:

- the publisher CronJob has a recent successful completion;
- `/` and representative content routes have Quartz markers and no alternate
  generator markers;
- the left sidebar, search, dark/reader controls, and current plan links exist;
- Grafana placeholders include both interactive and PNG fallback URLs and the
  browser CSP permits `graphs.verdify.ai` frames;
- both internal split-horizon and public Cloudflare DNS paths return the same
  content generation;
- only the exact production IngressRoute owns `lab.verdify.ai`/`labs.verdify.ai`.

## Delivery and rollback

All durable Kubernetes changes are committed to the prod overlay and reconciled
by `verdify-prod-dark`. Do not patch the Deployment, Service, PVC, CronJob, or
IngressRoute directly.

Roll back the publisher image and matching schedule together in Git. Keep
the last validated bundle and the retained claim intact.

The alternate Astro implementation, its stage host, release runtime,
occurrence-export path, candidate manifests, build profiles, and images were
retired on 2026-08-30. Git history retains their source for audit only.
