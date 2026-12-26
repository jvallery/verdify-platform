# Rotate a database password

Use this when the password of a login of `verdify-db` leaked, or may have leaked, or when somebody who knew it leaves.
It covers all fourteen logins of the database. Rotate only the one that is affected. If you do not know which one it is,
rotate the owner first and then the others one by one.

The Secret names and keys are the contract in [`deploy/k8s/SECRETS.md`](../../deploy/k8s/SECRETS.md). The values come
from the maintainer's production secret bundle, outside this repository.

## The logins

| Login | Secret and key | Who logs in with it | Way |
|---|---|---|---|
| `verdify` (owner, superuser) | `verdify-app-secrets` / `POSTGRES_PASSWORD` | the PreSync hooks `verdify-migrate`, `verdify-runtime-role-bootstrap`, `verdify-mcp-runtime-role-bootstrap`, `verdify-experiment-v2-credential-bootstrap`, `verdify-six-runtime-role-bootstrap` and `verdify-maintenance-runtime-role-bootstrap`. `verdify-db` has it in its environment and reads it only when it makes a new, empty database | A |
| `verdify_api_runtime_login` | `verdify-app-secrets` / `VERDIFY_API_RUNTIME_DB_PASSWORD` | Deployment `verdify-api` | B |
| `verdify_ingestor_runtime_login` | `verdify-app-secrets` / `VERDIFY_INGESTOR_RUNTIME_DB_PASSWORD` | Deployment `verdify-ingestor` | B |
| `verdify_experiment_v2_equipment_source_collector_login` | `verdify-app-secrets` / `VERDIFY_EXPERIMENT_EQUIPMENT_SOURCE_COLLECTOR_DB_PASSWORD` | Deployment `verdify-ingestor` | B |
| `verdify_mcp_runtime_login` | `verdify-mcp-runtime-db` / `password` | Deployment `verdify-mcp` | B |
| `verdify_dashboard_runtime_login` | `verdify-dashboard-runtime-db` / `password` | Deployment `verdify-operator-api`, CronJob `verdify-greenhouse-brief` | C |
| `verdify_grafana_runtime_login` | `verdify-grafana-runtime-db` / `password` | Deployment `verdify-grafana` | C |
| `verdify_setpoint_server_runtime_login` | `verdify-setpoint-server-runtime-db` / `password` | Deployment `verdify-setpoint-server` | C |
| `verdify_lab_publisher_runtime_login` | `verdify-lab-publisher-runtime-db` / `password` | CronJob `verdify-lab-publisher` | C |
| `verdify_vision_runtime_login` | `verdify-vision-runtime-db` / `password` | CronJob `verdify-vision` | C |
| `verdify_matview_refresh_runtime_login` | `verdify-matview-refresh-runtime-db` / `password` | CronJob `verdify-band-curve-refresh` | C |
| `verdify_db_exporter_runtime_login` | `verdify-db-exporter-runtime-db` / `password` | Deployment `verdify-db-exporter` | C |
| `verdify_db_dump_runtime_login` | `verdify-db-dump-runtime-db` / `password` | CronJob `verdify-db-backup` | C |
| `verdify_db_base_backup_runtime_login` | `verdify-db-base-backup-runtime-db` / `password` | CronJob `verdify-db-base-backup` | C |

Iris (`verdify-hermes-iris`) and the dashboard web have no database login: they go through MCP and the operator API.
The restore drills open their own copy and use no login of production.

Compare the table with the database first. A login that is missing here belongs into it:

```sh
scripts/verdify-db.sh prod -c "SELECT rolname, rolsuper FROM pg_roles WHERE rolcanlogin ORDER BY 1;"
```

## Rules

- **Never show a value.** Do not print it, log it, paste it, put it on a command line or write it to a plain file.
- **The new value** is 64 lowercase hexadecimal characters from 32 random bytes. The hooks refuse another shape for the
  logins of way B, and some programs put the password into a URL without encoding it. It differs from the password of
  every other login: the hooks check that as well.
- **Ingestor:** one replica, strategy `Recreate`. It is the only writer to the controller, so restart it once and check
  the connection.
- **No other release at the same time.** A full sync rolls out everything that waits on `main`. For ways B and C diff the
  render against production first ([`laptop-operator.md`](laptop-operator.md) section 2).
- A program keeps its open connections when the password changes. Only a new connection needs the new one, so the order
  below leaves no program without a password that works for longer than its restart.

## Before every way

1. The newest nightly backup succeeded, and no sync of `verdify-prod-dark` runs.
2. Seal the new value in the production bundle. Change only the affected key, and leave the other keys of
   `verdify-app-secrets` as they are: among them is the controller's API key.
3. Keep the old encrypted revision. It is the way back.
4. After the merge, check that the Secret arrived, by its name, its keys and its `resourceVersion` only.

If the Secret is immutable, it cannot take a new value. The Secrets of the Grafana, setpoint server, lab publisher,
vision and matview logins are. Give the new value a Secret with a new name, and point the program, its bootstrap hook
in `deploy/k8s/components/runtime-role-boundary/` and `deploy/k8s/SECRETS.md` at it in one pull request.

## Way A: the owner

No service logs in as the owner, so nothing restarts. Until step 1 is done, the hooks of a sync fail: start none.

1. Give the role the new password. `\password` asks twice and sends only a verifier. Type it into an interactive session:

   ```sh
   scripts/verdify-db.sh prod          # then: \password verdify
   ```

   Do not make another owner role: `verdify` owns every relation.
2. Prove it with the next full sync: all six hooks log in as the owner. If no release waits, run one at the commit that
   production has.

`verdify-db` itself keeps the old value in its environment until its next restart. That does no harm, and it is no reason
to restart the database.

## Way B: API, ingestor, collector, MCP

The hooks of these four set the database's password from the Secret at **every** full sync. So the sync does the change:

1. Run the full sync of [`laptop-operator.md`](laptop-operator.md) section 2 at the commit that production has. The
   hooks install the new value and log in with it.
2. Restart the program at once, because its pods still have the old value:

   ```sh
   kubectl -n verdify-prod rollout restart deployment/verdify-api         # or verdify-mcp, or verdify-ingestor
   kubectl -n verdify-prod rollout status deployment/verdify-api --timeout=5m
   ```

The other way round matters too: after a new value has arrived in one of these keys, the next full sync of anybody
changes the password, and the pods that run lose their next connection. So do not leave step 1 for later.

## Way C: the other nine

The hooks set these passwords only while the role has none. They refuse a Secret that does not match an existing
password, and the sync fails. So take the old password away and let the hook install the new one:

1. Choose a time when no Job of the program runs. For a CronJob, wait until its run has ended.
2. Take the password away. From here on the login cannot open a new connection:

   ```sh
   scripts/verdify-db.sh prod -c "ALTER ROLE verdify_<name>_runtime_login PASSWORD NULL;"
   ```

3. Run the full sync at once, at the commit that production has, or at the commit with the new Secret name. The hook
   installs the value and logs in with it.
4. Restart the program if it is a Deployment. For a CronJob nothing is needed: the next run reads the Secret.

This is the way on which a restored nightly set gets its passwords
([restore runbook](db-backup-pair-restore.md#from-a-nightly-set-instead)). As a rotation in production it has not been
used yet.

## Check

- The hooks of the sync succeeded, and their Pods are new.
- The program is Ready and has no `password authentication failed` in its log. For a CronJob, read its next run.
- The database's log shows no refused login: `kubectl -n verdify-prod logs statefulset/verdify-db -c postgres --since=15m`.
- The old value is refused. Try it once from a session that holds it only in memory, and note only "refused".
- After the ingestor, API or MCP: `scripts/k3s-smoke.sh smoke` and `device-monitor`
  ([operator checks](prod-promotion.md#operator-checks)). `device-monitor` shows exactly one connection to the controller.

## The way back

Bring back the old encrypted revision of the Secret, and then repeat the same way with it. If the old value leaked, do not
go back: repair the new one. Roll back no image, no migration and no other key for this.

The owner's password was rotated on 10 July 2026, before the services had logins of their own. The record is at
[0c957370](https://github.com/jvallery/verdify-platform/blob/0c957370a687cc6ef35c4f1bcf89b0e0f7729870/docs/security/database-credential-rotation-closeout-2026-07-10.md).
