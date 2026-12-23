# Lab site and public web: what to check

The site `lab.verdify.ai` and the public endpoints of the API. [docs/design/lab-site.md](../design/lab-site.md) says what the site is and how to change a sentence, [docs/runbooks/lab-content-pipeline.md](../runbooks/lab-content-pipeline.md) how it is published.

## Files

- `deploy/k8s/lab-content/`: the pages, the list of the photos and the old addresses.
- `scripts/lab-numbers.py`, `scripts/lab-export-csv.py`: the blocks and the data files. `scripts/lab_publisher_db.py` reads the database for both.
- `site/`: Quartz with the theme, the menu (`quartz/components/SiteNav.tsx`), the footer (`quartz.layout.ts`) and the lock file. It is the only generator, and the image of the web server carries no content.
- `scripts/lab-publish-k3s.sh`, `scripts/rebuild-site.sh` and `scripts/Dockerfile.lab-publisher`: the publisher and its image.
- `deploy/k8s/components/lab-site/`: the CronJob, the web server with its redirects, and the origin.
- `api/`: the public endpoints and their response models.

The generators and checks of the old site (most of `scripts/generate-*.py`, `site-doctor.py`, `lint_public_site.py`) are still here, but nothing in production calls them (#2229).

## Checks for a change here

- A page: `.venv/bin/python scripts/check-lab-pages.py`. A new page also needs its line in the menu.
- The numbers: `.venv/bin/python -m pytest -q tests/test_lab_numbers.py tests/test_lab_export_csv.py`.
- The publisher, its workload or the redirects: `.venv/bin/python -m pytest -q tests/test_lab_publish_k3s_guard.py` and `kustomize build deploy/k8s/overlays/prod`.
- The theme, the menu or a plugin: build the site and look at it, at 1280 and at 390 pixels. The image build runs the node tests named in `scripts/Dockerfile.lab-publisher`.
- A chart: it is on the list of public shares (`site/quartz/plugins/transformers/grafana-public-shares.json`) and draws with data.
- The API: every answer has its model in `verdify_schemas/api.py`: `.venv/bin/python -m pytest -q tests/test_public_api.py`. Its database login has the rights that migration 338 lists and no other, so a route that reads another table needs a migration first.
- Leave the output guard where it is: before the build, before the tree is put in place, and again on the origin and the web servers.
