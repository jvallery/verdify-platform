# Signed firmware artifacts

The suspended `verdify-firmware-builder` compiles and archives one exact Git
revision. It cannot reach the controller. Its build initContainer has the
existing compile-time Wi-Fi/API/OTA settings, but no signing key. A separate
cosign container signs the archived `release.json`; only that container mounts
`verdify-firmware-signing`, whose encrypted file is in the maintainer's production secret bundle.
The public key is pinned in this product's `cosign.pub` ConfigMap input.

The independent suspended `verdify-firmware-flasher` has no Git, Wi-Fi, API or
signing credential. It stages a private copy of the reviewed artifact, verifies
the cosign bundle with the pinned key, checks all binary hashes and the exact
reviewed manifest digest, and defaults to verification only. Its only permitted
network destination is the controller, and it uses TCP/3232 only. Neither template uses TCP/6053.

A flash Job's pod has a second network card in the controller's network, from the attachment
`verdify-firmware-flasher-vlan10`, and uploads through it. The upload does not cross the gateway, so a change of the
internet line cannot cut it. Three things follow:

- **One pod at a time.** The attachment has one fixed address. The CronJob's `concurrencyPolicy` does not cover Jobs
  made by hand, so step 5 looks for another holder first. Never make a Job straight from the flasher's CronJob: it
  would only verify, but hold the address. The helper's build and verify Jobs and its inspect Pod get neither the card
  nor its placement.
- **Placement.** The pod runs only on a node with the label `verdify.io/firmware-network-ready: "true"`. The
  maintainer sets it, and defines the attachment, outside this repository.
- **Limits.** The attachment lets the pod send to the controller's address and to no other in that network. It does
  not limit the port. The NetworkPolicies bound the first card only; the one that admits the controller through the
  gateway stays, because the way back needs it ("The second network card fails", under Rollback).

The builder writes `secrets.yaml` with real YAML escaping (`firmware_release.py
secrets-yaml`). The file also carries the controller's own network settings from ConfigMap
`verdify-controller-network`; the builder refuses values that are not addresses or a gateway
outside the controller's subnet. After the compile it checks, value-blind, that each Wi-Fi and OTA
literal in the generated `main.cpp` equals its Secret and appears in
`firmware.ota.bin` (`check-credentials`). A failure stops the build before the
archive and the signature, because a Wi-Fi mismatch is the one failure an OTA
rollback cannot reach. The same command checks the API input, which ESPHome
writes as a byte array for the API and, inherited, for the OTA component: the API
must have it, each use must equal the selected field, and the image must hold
it. The report holds names, counts and booleans only.

A build compiles in the field `ESP32_API_KEY` of `verdify-app-secrets`, the one
the ingestor reads outside a key rotation. `firmware-release-job.py build --api-key ESP32_API_KEY_NEXT`
selects the staged field instead, for that one Job. The option takes one of
these two names, never a value, and every other action refuses it. It does not
create the field: without it the Job's container does not start and nothing is
signed. It does not change what the ingestor or another client uses, so an image
built this way is flashed only by the order under "API key rotation" below.
Its signed `release.json` and the receipt of a `verify` Job name the field as
`api_input_field`; an image without that entry has the default. Credential parity
does not compare the API input, so read the receipt before a flash. Archives are
immutable for each commit: a staged build of a commit leaves no room for a default one.

## Archive handling

Treat the entire firmware archive and every backup or exported copy as secret
material, including compiled binaries and older generated sources. Source
minimization does not make an archive safe to publish. Never print its contents
in logs, attach them to an issue or pull request, or serve them from a public
artifact endpoint.

In the cluster, the release Jobs can read their mounted archive. Cluster
administrators and principals allowed to create workloads that mount the claim,
or to exec into an archive-mounted workload, can also read it; permission to read
Kubernetes Secrets is not required. Restrict those capabilities to authorized
release operators. Backup readers and storage administrators are also archive
readers and must handle copies under the same restriction.

The builder's `/work` is a memory-backed `emptyDir` bounded at 2 GiB. Its 6 GiB
container memory limit includes that volume and leaves 4 GiB for the compiler;
the 4 GiB request includes the volume plus a 2 GiB process allowance. The first
build after changing this template must confirm that these bounds fit the build.

New archives replace generated `main.cpp` with a fixed omission notice: even its
configuration comments and byte arrays are excluded. Debug from the source
commit's snapshot and `firmware.elf`. After checking the original build, the
archiver records only offsets and lengths in `credential-locations.json`; the
signed manifest binds that file together with the binaries. `SOURCE_SHA256SUMS`
covers the omission notice, not the original generated source. Older archives
remain unchanged and usable for recovery.

The revision must hold firmware that passed the climate law simulation over the full weather year.
A pull request that changes the firmware or another input of the simulation runs the full year on
its merge with the `main` of that moment. If another such pull request merged after that run, only
a run of `ci` on `main` tests the two together: the nightly one, or one that you start with
`gh workflow run ci.yml --ref main`. Then build the revision it passed on. The log of
`validate-containment-firmware` ends with the form that ran: `mode=full` counts, `mode=quick` (two
weeks of each season) does not.

Only a commit on `main` can be built or flashed. The builder refuses any other commit after its clone, before it
assembles `secrets.yaml` or compiles. `scripts/firmware-release-job.py` fetches `main` and refuses to make a `build` or `flash` Job
for any other commit, printed or submitted. One exception exists, for `flash` only:
`deploy/k8s/components/firmware-builder/way-back-releases.json` names signed releases from outside `main` that may
be sent back, each by its full commit and the SHA256 of its signed manifest. The helper reads the list from `main`,
so an entry counts once its pull request is merged. The list never allows a build, and a listed release still needs
its signature, its bytes, no `WITHDRAWN` marker and the preflight.

When GitHub does not answer, the helper uses the last `main` that this clone fetched and says so. `main` only moves
forward, so what was on it still is; a newer commit stays refused until GitHub answers. A clone whose `origin` is
not this repository is refused, with the command that sets it. The flasher also refuses a flash Job without the mark
that the helper sets after its source check, so a helper from an old checkout cannot send anything.

Prepare and inspect Jobs before submission:

```sh
python3 scripts/firmware-release-job.py build --revision FULL_SHA --name JOB_NAME
python3 scripts/firmware-release-job.py verify --revision FULL_SHA --expected MANIFEST_SHA256 --name JOB_NAME
```

Without `--submit` the helper creates nothing; add `--submit` to run the Job. The helper binds the same full revision in
both build containers. Archives use the full source revision as their directory
name and cannot overwrite an existing directory. A failed partial archive stays
preserved for diagnosis; do not remove or overwrite it to manufacture a receipt.
Local version-named archives also refuse replacement. Retry a failed archive
under a new version/source revision; use `make firmware-promote-last-good` to
promote an existing accepted local archive without re-archiving it.

The build Job takes its image and its script from the cluster and the firmware from
the revision, and the two must fit. Sync production before you build the first
revision with a changed builder. The change to ESPHome's native ESP-IDF toolchain
(#2223) is one: the builder from before it cannot build a revision from after it, nor
the other way round. A Job that does not fit fails before it archives or signs anything.
The change to ESPHome 2026.12.3 is another: the builder now accepts only that release, so
it builds no revision from before #2640.
The builder also checks the archive format before assembling settings or
compiling: a source revision with an older archiver cannot make a new archive.
This check applies only to builds; an existing signed release can still be
verified or sent back through the recovery path.

After a successful build, review `/artifacts/FULL_SHA/release.json` and record
its SHA256. A verification-only Job exercises staging, signature and hash
verification without device contact. The manifest binds the source repository,
revision, firmware version, immutable compiler image and every build
artifact. `release.sigstore.json` is a standard cosign v3 bundle with a P-256
signature. Private builds use an empty signing-service configuration: nothing
is uploaded to a public transparency log or timestamp service. The trusted key
comes independently from Git, never from the bundle.

`firmware.factory.bin` is the full image, with the boot loader and the partition
table. It is for a spare board or one that no longer starts, not for the running
controller: it is written at offset 0 over a USB cable, and no Job sends it.
Older releases lack it and stay valid.

An update over the air replaces only the application. The controller keeps its
boot loader and its partition table, so `firmware/partitions.csv` is the table it
has, and the compile check refuses a build with another table or with other
settings for the boot loader (`FIRMWARE_PARTITION_TABLE` and `FIRMWARE_SDKCONFIG`
in its log).

The stored settings stay through an update and through the way back. ESPHome 2026.12
stores them in a new form that a build of 2026.11 cannot read. Our builds keep the old
form: `CONFIG_NVS_LEGACY_DUP_KEYS_COMPATIBILITY` in `greenhouse.yaml` and the entity
keys in `api_batch_patch/patch.py`. Remove neither while a signed release of 2026.11
may still be sent back; `tests/test_firmware_settings_way_back.py` shows what is lost
without them.

Select action `flash` only for a release whose build and verify Jobs passed.
Keep the rollback artifact and save the way back first (steps 2 and 5). `flash --submit` runs the preflight itself and
creates no Job when it refuses. The flasher uploads the verified private binary without
recompiling; the operator then performs the existing database-backed version
and sensor-health checks. A software signature is not device-side enforcement:
signed-app verification/Secure Boot remains deferred under DR-48. The existing
OTA password, physical qualification and network-owner ACL acceptance remain
separate requirements. This pipeline does not rotate credentials or promote a
new last-good image automatically.

## Withdraw a signed release

The presence of `/artifacts/FULL_SHA/WITHDRAWN` withdraws exactly that release.
The marker is separate from the signed manifest and binaries: do not edit or
delete an artifact, signature, receipt or `last-good` pointer. Marker contents
are neither interpreted nor printed. Any entry with that name, including an
unreadable file, directory or dangling symlink, refuses the release.

Staging refuses a withdrawn release. The final verifier/uploader also reads the
live volume after verifying its private copy and immediately before loading the
device transport, so withdrawal after staging still refuses upload. An absent
or unreadable volume or release directory is an error, never permission to
flash. Repair access before retrying, including for rollback. A readable release
directory without the marker follows the existing signature and byte checks.

Sync the release tools and flasher template together before first use. The Job
generator refuses an older template without the final container's read-only
artifact mount. Older generators using the updated template are protected by
the runtime check too. A Job using the updated tools without that mount fails
closed. A saved manifest referencing an older tools ConfigMap still uses the
older code, however: pruning is off, so syncing does not remove that bypass.
Inventory live workload references and saved Job consumers, including emergency
rollback manifests. Regenerate them with the updated tools and mount, preserving
their reviewed release identities, and prove the rollback path with a verify-only
Job and a server-side dry run. Only then delete unreferenced older tools ConfigMaps
by exact name. Do not remove tools that an active Job or recovery path still needs.
Do not reuse an already-running Job to qualify this change.

Before changing a marker, identify the full revision and version from the
release manifest, check its consumers and rollback references, and confirm no
build or flash Job is active. Wait for an active flash to complete and confirm
the device state before withdrawal; never interrupt an in-progress upload.
The check cannot recall an upload already in progress. Coordinate marker writes
with flash submission, including the small interval after the final check.

Use a short-lived maintenance Job with the verifier's deny-egress label, no
device settings or token, and only the artifacts volume made writable. This
derives that Job from the existing inspection template:

```sh
python3 scripts/firmware-release-job.py inspect --name JOB_NAME | python3 -c '
import json, sys
p = json.load(sys.stdin)
s = p["spec"]
for v in s["volumes"]:
    if v["name"] == "artifacts":
        v["persistentVolumeClaim"]["readOnly"] = False
for m in s["containers"][0]["volumeMounts"]:
    if m["name"] == "artifacts":
        m["readOnly"] = False
print(json.dumps({"apiVersion": "batch/v1", "kind": "Job", "metadata": p["metadata"],
    "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 300, "ttlSecondsAfterFinished": 600,
        "template": {"metadata": {"labels": p["metadata"]["labels"]}, "spec": s}}}))
' | kubectl --context vallery -n verdify-prod create -f -
```

After its pod is Ready, use `kubectl exec job/JOB_NAME -- ...` to run the following
Python with the selected full revision (not a version or abbreviated SHA).
Record hashes of the release's files before and after the marker write; they
must remain identical. The exclusive create refuses an existing marker:

```python
from pathlib import Path
import sys
sys.path.insert(0, "/release-tools")
from firmware_release import release_directory
directory = release_directory(Path("/artifacts"), "FULL_SHA")
with (directory / "WITHDRAWN").open("x"):
    pass
```

Prove refusal with the network-free eligibility command in that same Job:

```sh
kubectl --context vallery -n verdify-prod exec job/JOB_NAME -- \
  python3 /release-tools/firmware_release.py check-release --revision FULL_SHA
```

It exits 64 with `is withdrawn (WITHDRAWN)`. An unmarked release exits 0 with
`withdrawn: false` and `device_contact: false`. This checks eligibility only, not
signatures or artifact bytes. A normal `verify` Job checks those as well and
also refuses withdrawal, with no controller contact. Inspection and forensic
reads remain possible for a withdrawn release.
If a Job fails before its final container starts, read
`kubectl logs job/JOB_NAME -c stage-reviewed-artifact` for the withdrawal refusal;
final-check refusals appear in `-c flash-reviewed-artifact`.

To undo, confirm the exact release again and remove only its marker with
`(directory / "WITHDRAWN").unlink()` in the maintenance Job. Repeat eligibility
and full `verify` checks for it and the intended rollback release. Removing the
marker changes no signed bytes and makes the normal release path available
again. Delete the maintenance Job by exact name after the checks so the volume
is released. Keep the withdrawal reason and receipts in private operating notes.

## Signed flash procedure

The procedure the engine release followed on 2026-11-03. `make firmware-deploy`,
`make firmware-rollback` and `scripts/firmware-rollback.sh` are not part of it:
they need a host with `firmware/artifacts`, esphome and the OTA secret, and the
rollback target flashes `last-good`, which need not be the release that ran last.

Take every identity from the build and verify receipts. Never derive one from
local git or `date`: the archive's short SHA has 8 characters and a local one 9,
so a recomputed version can never match.

An update may go at any hour and with people in the greenhouse: the live checks below
decide. A restart ends a watering run that is under way, and the ledger then shows it as
`short`. Read `irrigation_ledger` after the flash and start the missing pulses or minutes
with a run-now.

```sh
export VERDIFY_DB_BACKEND=kube
k() { kubectl --context vallery -n verdify-prod "$@"; }
CAND_REV=FULL_SHA; CAND_MANIFEST=MANIFEST_SHA256; V=FIRMWARE_VERSION
# The release running now, which is the rollback target.
RB_REV=FULL_SHA;   RB_MANIFEST=MANIFEST_SHA256;   RV=FIRMWARE_VERSION
RB_BIN=PRIVATE_DIR/rollback.ota.bin    # on the operator host
```

Look at the state of the house first; there is no fixed day or hour. A boot loop or a dead link can leave the house without
software heat, decaying toward outdoor air with a time constant of about 3 hours
(an estimate), and there is no hardware thermostat as a backstop (#1296). Flash when the
house can ride that out (warm inside, mild outside, both heaters answering), or with
someone able to reach it. If the release has a
no-water rule, disable the lines and slots it covers first, and read them back:
the first program push carries every enabled line and slot within about a minute
of connect.

### 1. Verify both releases

```sh
python3 scripts/firmware-release-job.py verify --revision "$CAND_REV" --expected "$CAND_MANIFEST" --name JOB_NAME --submit
k wait job/JOB_NAME --for=condition=Complete --timeout=180s
k logs job/JOB_NAME -c flash-reviewed-artifact
# Then the same for "$RB_REV" and "$RB_MANIFEST", under another Job name.
```

Each must print `verified_artifact_bytes: true`, `device_contact: false` and the
receipt's version and manifest. A difference is a stop. The artifacts PVC is RWO,
so no flash Job may start until these pods have finished.

`$RV` must be what the controller runs now, or the parity check below says nothing
about the connected image. `python3 scripts/firmware-release-job.py pin
--firmware-version "$RV"`, without `--submit`, refuses anything else and writes nothing.

### 2. Credential parity and rollback bytes

The builder's check proves an image matches the Secret on the day it was built.
It cannot show that the Secret still matches the image the controller runs. One
read-only Pod does both checks: it mounts the PVC read-only and holds no Secret
and no token, and its label selects the deny-all-egress NetworkPolicy.

```sh
python3 scripts/firmware-release-job.py inspect --name POD_NAME --submit
k wait pod/POD_NAME --for=condition=Ready --timeout=120s
k exec POD_NAME -- python3 /release-tools/firmware_release.py credential-parity --revision "$CAND_REV" --running "$RB_REV" --expected "$CAND_MANIFEST"
```

It prints only setter names and counts, for `set_ssid`, `set_password` and
`set_auth_password`, and exits nonzero unless every count passes.

For new candidates, it checks the locations file and binary against the manifest
digest verified in step 1, then reads the candidate's values in memory from those
binary locations. Missing, malformed or unsigned locations refuse. Legacy
candidates use their generated source; either format can be compared with an
older or newer running binary. A local `make firmware-archive-artifacts` copy has no signed
manifest and cannot serve as a new-format parity candidate until signed through
the release path. Its archive step still checks the build, using local build
settings when they are absent from the environment, before updating last-good.
It resolves the same `SECRETS_SRC` input as the compile wrapper, even after that
wrapper has removed its temporary link. A missing input refuses before copying.

| Output | Meaning | Action |
|---|---|---|
| `literals` 1, `candidate` and `running` at least 1, for all three | The candidate carries what the connected image carries | Pass |
| `running` 0 with `candidate` at least 1 | The candidate has a credential the connected image lacks | Stop. Do not flash |
| `candidate` 0, `literals` other than 1, or an error | Inconclusive | Not passed. If it cannot be settled, do not flash unattended |

The preflight wants the rollback binary as a local file, the exact bytes of the
release that is running. `firmware.ota.bin` and `firmware.factory.bin` contain the
Wi-Fi password, the OTA password and the API key: never send one through a pod log,
keep the copy at mode 0600 in a private directory. A rollback needs it, and the saved way back of step 5, for as long
as this release may go back: delete both after the next flash. Do not use `/artifacts/last-good.ota.bin`, which need not be the running
release.

```sh
k exec POD_NAME -- sha256sum "/artifacts/$RB_REV/release.json"    # must equal $RB_MANIFEST
k exec POD_NAME -- python3 -c "import json;print(json.load(open('/artifacts/$RB_REV/release.json'))['files']['firmware.ota.bin'])"
umask 077; k exec POD_NAME -- cat "/artifacts/$RB_REV/firmware.ota.bin" > "$RB_BIN"
sha256sum "$RB_BIN"; wc -c "$RB_BIN"                              # must equal the manifest's sha256 and bytes
k delete pod POD_NAME --wait=true; k get pod POD_NAME             # must be NotFound: the PVC is RWO
```

### 3. Preflight

`flash --submit` runs it again right before it creates the Job, always on the production database, and refuses with
it. Export its variables, so that both runs see them, and run it once by hand before the wet gate, where a refusal
costs nothing:

```sh
export FIRMWARE_ROLLBACK_BIN="$RB_BIN" FIRMWARE_ROLLBACK_SHA256=SHA256_FROM_THE_MANIFEST
export FIRMWARE_OTA_FREEZE_OVERRIDE_REASON='WHY THIS ROLLBACK RELEASE, NAMING ITS MANIFEST'
bash scripts/firmware-deploy-preflight.sh
```

Required: exit 0, `Verified provisional rollback candidate (not accepted
last-good)`, and one new `deploy_override` row in `alert_log` for each run. Since #390 the
preflight also denies a release while the device's irrigation program differs
from the newest confirmed push, while a dwell-governed relay has cycled faster in
the last hour than its live min-on plus min-off allows, while the law's
`climate_law_state` record is older than 120 s or reports `no_temperature` or
`humidity_invalid`, or while no outdoor source (`station` or `intake`) has been
reported in the last 10 minutes. The reason
variable only records why this rollback release is used; there is no bake or
weekly gate for it to clear. Do not set
`ALLOW_FIRMWARE_DEPLOY_GUARD_OVERRIDE` or `FIRMWARE_DEPLOY_OVERRIDE_REASON`, which
weaken the alert and telemetry guards. Only a rollback may need them (Rollback, below).

### 4. Wet gate

The upload blocks the main loop. A running image without the `ota.on_begin` hook
(#1276) does not close relays first, so a relay that is ON when the upload starts
stays ON until the reboot or the abort.
Uploads have held about 10 s, and some up to about 6 minutes. Pulse timers do not
count during the hold. Re-read this every 30 s and submit on the first clean read
(`scripts/verdify-db.sh prod -c "$GATE"`):

```sql
WITH r AS (SELECT recorded_at, gap_requested FROM equipment_state_source_receipts ORDER BY source_observed_through DESC LIMIT 1),
a AS (SELECT ts, relay_truth rt FROM climate_action_log ORDER BY ts DESC LIMIT 1),
c AS (SELECT vpd_avg, flow_gpm, temp_avg, water_total_gal FROM climate ORDER BY ts DESC LIMIT 1),
b AS (SELECT vpd_high AS value FROM fn_band_setpoints(now())),
d AS (SELECT ts, uptime_s FROM diagnostics WHERE uptime_s IS NOT NULL AND ts <> date_trunc('minute', ts) ORDER BY ts DESC LIMIT 1),
st AS (SELECT value FROM system_state WHERE entity = 'dispatcher_stage' AND ts > now() - interval '30 days' ORDER BY ts DESC LIMIT 1),
w AS (SELECT count(*) n, coalesce(string_agg(equipment, ',') FILTER (WHERE state), 'none') wet_on FROM (SELECT DISTINCT ON (equipment) equipment, state FROM equipment_state WHERE equipment IN ('fog','drip_wall','drip_wall_fert','drip_center','drip_center_fert','fert_master_valve','mister_center','mister_south','mister_south_fert','mister_west','mister_west_fert') ORDER BY equipment, ts DESC) s)
SELECT round(extract(epoch FROM now() - r.recorded_at)) AS receipt_s, r.gap_requested AS gap, round(extract(epoch FROM now() - a.ts)) AS action_s, round(extract(epoch FROM now() - d.ts)) AS diag_s, d.uptime_s AS u0, w.n AS rows_seen, w.wet_on, c.flow_gpm AS flow, c.water_total_gal AS water_gal, round(c.temp_avg::numeric, 2) AS temp, round(c.vpd_avg::numeric, 3) AS vpd, round(b.value::numeric, 3) AS vpd_high, st.value AS stage, a.rt->>'heat2' AS heat2, a.rt->>'fan1' AS fan1, a.rt->>'fan2' AS fan2, a.rt->>'vent' AS vent,
(now() - r.recorded_at < interval '60 seconds' AND NOT r.gap_requested AND now() - a.ts < interval '120 seconds' AND now() - d.ts < interval '90 seconds' AND w.n = 11 AND w.wet_on = 'none' AND a.rt->>'fog' = 'false' AND a.rt->>'mister_center' = 'false' AND a.rt->>'mister_south' = 'false' AND a.rt->>'mister_west' = 'false' AND c.flow_gpm = 0 AND b.value - c.vpd_avg >= 0.20) AS hard_pass,
(st.value = 'ordinary' AND a.rt->>'heat2' = 'false' AND a.rt->>'fan1' = 'false' AND a.rt->>'fan2' = 'false' AND a.rt->>'vent' = 'false') AS soft_pass
FROM r, a, c, b, d, st, w;
```

| Result | Action |
|---|---|
| `hard_pass` and `soft_pass` true | Submit |
| `hard_pass` true, `soft_pass` false | Re-read for up to 20 minutes, then submit and record why. heat1 ON is normal and not in the check |
| `hard_pass` false from a relay, flow or the margin | Wait, pulses run 46-84 s. Still failing after 10 minutes is an anomaly: do not flash |
| `hard_pass` false from a stale `receipt_s`, `action_s` or `diag_s` | Telemetry fault. Do not flash until it clears |

The 0.20 kPa margin below the band's VPD high edge is a judgement call, so that a mist pulse is
unlikely to start as the upload begins. Do not gate on `water_flowing`, which lags
flow by up to about 2 minutes. Record `u0` as U0, and the full row in the receipt.

### 5. Flash

Save the way back first. The file is the complete flash Job of the release that runs now. It holds no secret value,
only the names of the Secrets. The helper checks its source when it writes it, and the file then needs neither
GitHub nor the database:

```sh
python3 scripts/firmware-release-job.py flash --revision "$RB_REV" --expected "$RB_MANIFEST" --name WAY_BACK_JOB_NAME > PRIVATE_DIR/way-back.json
k create --dry-run=server -f PRIVATE_DIR/way-back.json    # the server accepts it; nothing is created
```

`--submit` adds the source check and the preflight, some seconds, between the clean read of the wet gate and the
upload. The margin of the wet gate covers them.

The first command must print nothing: a pod that it names holds the flasher's address.

```sh
k get pods -o json | jq -r '.items[] | select(.status.phase == "Pending" or .status.phase == "Running") | select(.metadata.annotations["k8s.v1.cni.cncf.io/networks"] // "" | contains("verdify-firmware-flasher-vlan10")) | .metadata.name'
python3 scripts/firmware-release-job.py flash --revision "$CAND_REV" --expected "$CAND_MANIFEST" --name JOB_NAME      # inspect only
python3 scripts/firmware-release-job.py flash --revision "$CAND_REV" --expected "$CAND_MANIFEST" --name JOB_NAME --submit
k logs -f job/JOB_NAME -c flash-reviewed-artifact    # retry until the init containers finish
```

This is the only device write. If `--submit` errors, run `k get job JOB_NAME`
first: the request has a 15 s timeout and may have succeeded, and a manual Job
bypasses the CronJob's `concurrencyPolicy`, so never create a second one on a guess.
The Job has a 600 s deadline and a killed pod's log can vanish, so stream from the
start. `SuccessCriteriaMet` and `FailureTarget` are interim conditions: wait for
`Complete` or `Failed`, and record that transition as T.

### 6. The device decides, not the Job

Run this whatever the Job says, then read the newest diagnostics row after T:

```sh
bash scripts/wait-for-firmware-version.sh "$V" --timeout 300
```

| Row | Job | Meaning | Action |
|---|---|---|---|
| `V` | Either | Committed. A Failed Job here is a lost final ack | Continue. Never re-flash |
| `RV`, `uptime_s` below U0 | Either | A revert or a crash during the attempt | Record `reset_reason`. No re-flash |
| `RV`, `uptime_s` above U0, row later than T+180 s | Failed | Image unchanged: the device can commit and reboot up to 90 s after a failed Job | At most one retry under a new Job name, after the wet gate, and only for a transport error after auth. Never on `Authentication invalid` or a manifest or signature refusal |
| `RV`, `uptime_s` above U0, after T+180 s | Complete | Contradiction | Treat as unknown. Do not flash. Report |
| Another version, or no row by T+300 s with `ingestor_heartbeat` fresh | Either | Dark: a Wi-Fi mismatch, a crash loop or safe mode | Read the ingestor log for `ESP32 connection error`. Do not re-flash the candidate. Go to Rollback |

### 7. Post-flash checks

Set B, the boot, from the first row of the new version:
`to_timestamp(controller_time_epoch) - make_interval(secs => uptime_s)`. Do not
use `diagnostics.ts - uptime_s`, because rows lag by 33-37 s on OTA boots.

| When | Check | Pass |
|---|---|---|
| B+2 min | `system_state` `irr_engine` and `irr_program_id` | `irr_engine` true, newer than the flash. `src=rom`, then `src=nvs` with the expected program hash, normally within a minute of connect |
| B+2 min | Newest `irrigation_push` row | `confirmed_at` set, `reject_code` null |
| B+2 min | `bash scripts/k3s-smoke.sh device-monitor` | EXACTLY ONE. UNKNOWN naming a Job pod: re-run after 60-90 s. ZERO: re-sample 60 s later. More than one is a real failure that a firmware rollback does not fix |
| B+2 min | `system_state` `climate_law_state` and `climate_law_constants` | Rows newer than B; the constants hash equals the release's, and no `law_constants_mismatch` row opens |
| B+3 min | Ingestor log | `seeded=` and `writer_dispatch reason=transport_reconnect`. For 5 minutes, no `ValidationError` or `row failed schema validation` |
| B+5 min | `climate_action_log` `relay_truth` | heat1 true within about a minute of B if the house is under band low + 3.5 F (the law's `heat1_on_above_low_f`); the furnace waits one minimum off time (300 s) after a boot. Do not use `equipment_state`: the reboot's OFF edge is dropped, so its newest row keeps showing heat ON |
| B+5 to 10 min | `system_state` `dispatcher_stage` rows after B | `paced ...`, then `ordinary`. `held:readbacks` past 5 minutes: read `missing_params` in the ingestor log. An older `ordinary` row proves nothing |
| Uptime 360 s or more | `bash scripts/sensor-health-sweep.sh --since '10 minutes' --expected-fw "$V"`, with `--no-water` under a no-water rule | Zero FAIL. This is the decisive sweep: before 360 s a value from before the boot can still read fresh |
| B+10 min | Newest `setpoint_snapshot` against the desired values | Pushed values confirmed, none mismatched |
| B+20 min | `setpoint_delivery_stuck` | Not open |
| When the rows above pass | Close-out, below | |

Re-run a failing sweep once, after `max(diagnostics.ts)` has moved. Report water as
"no evidence of a valve opening, from telemetry": the ingestor can drop an ON edge
in the reconnect burst, the meter is coarse, and nothing here sees a stuck valve.
Relay-to-line mapping and the door stay unobserved until
someone is on site, so a green soak is "flashed, software canaries only", not
acceptance. Promoting the release to last-good stays a separate decision, with no
minimum wait.

### 8. Close-out and the pin

There is no hold before the pin and no wait before the next release (the owner,
2026-11-05): a newer build can be flashed as soon as it is ready, through these
same steps. When the checks above pass, re-run the sweep with a `--since` that
covers the time since B, and pin the accepted version:

```sh
python3 scripts/firmware-release-job.py pin --firmware-version "$V"            # refuses unless the controller reports it
python3 scripts/firmware-release-job.py pin --firmware-version "$V" --submit   # writes, then reads back
```

`alert_monitor` compares `diagnostics.firmware_version` with
`/srv/verdify/state/expected-firmware-version` in the ingestor pod every 300 s, and
this is the only supported path that writes that file. Until it moves, a healthy
flash opens `firmware_version_mismatch`; the sweep reports that as `Pin lags`, a
warning, only while live equals `--expected-fw`. After the pin, wait one alert cycle
and confirm no new row opens.

### OTA password rotation (#1009)

A rotation rides an ordinary release: the candidate is built with a new OTA
password while the flash authenticates with the one the controller runs. Secret
`verdify-prod/verdify-firmware-ota` carries the keys. Argo app
`verdify-prod-secrets-local-prod` delivers it (automated selfHeal, server-side
apply) from the
maintainer's production secret bundle, so every key change is a change to its file there: a live patch
is reverted within seconds. On 2026-11-07 a live `promote` was undone 9 s later,
leaving the pre-promote values and an orphan `ota_password_previous` key. A
value-blind helper does each sops edit (no value printed, logged or committed in
clear); merge it and let Argo sync before the step that needs it.

`scripts/firmware-ota-password-rotate.sh status` reads the live Secret and prints
key names and booleans only. Its `stage`, `promote` and `forget` modes read the
Secret's metadata first and refuse (exit 3, naming the file and the edit) while
Argo manages it.

| Key | Holds | Used by |
|---|---|---|
| `ota_password` | the password of the image the controller runs | every flash by default |
| `ota_password_next` | the staged new password, between stage and promote | the rotation build (`--ota-key ota_password_next`); a rollback flash while the rotated image runs |
| `ota_password_previous` | the old password, after promote | a flash while a pre-rotation image runs (after a rollback) |

1. Stage, before the build: add key `ota_password_next` holding the new
   password (at least 16 printable ASCII characters, no spaces, different from
   `ota_password`) to the KSOPS file, merge, and let Argo sync.
   `bash scripts/firmware-ota-password-rotate.sh status` must then list
   `ota_password_next` with `"next_differs_from_current": true`.
2. Build with it: `python3 scripts/firmware-release-job.py build --revision "$CAND_REV" --name JOB_NAME --ota-key ota_password_next --submit`.
   The builder's `check-credentials` proves the image carries exactly that value.
3. Credential parity (step 2 above) runs with `--rotate-ota`:
   `... credential-parity --revision "$CAND_REV" --running "$RB_REV" --expected "$CAND_MANIFEST" --rotate-ota`.
   It passes only when both Wi-Fi rows match and `set_auth_password` reads
   `literals` 1, `candidate` at least 1 and `running` 0, so a Wi-Fi change is
   still a stop.
4. Preflight, wet gate and flash as above, with the default key: the controller
   still runs the old password. A failed attempt that left the image unchanged
   retries with the default key too.
5. Once the device reports `$V`, it answers only to `ota_password_next`. A rollback
   from here uses `flash --revision "$RB_REV" --expected "$RB_MANIFEST" --ota-key ota_password_next`,
   so save the way back of the flash step with that key too,
   and the pre-rotation image it installs answers to `ota_password` again.
6. Promote, after the pin (step 8), in one commit to the KSOPS file:
   `ota_password` takes the `ota_password_next` value, `ota_password_previous`
   takes the old `ota_password` value, and `ota_password_next` is dropped. After
   the sync, `status` must list exactly `ota_password` and `ota_password_previous`.
   `ota_password` now holds
   the new value and `ota_password_previous` the old one, so every later build
   and flash uses the default key. After the sync, save the way back again
   with the command under "5. Flash" and without `--ota-key`: the controller answers to
   the new password, which `ota_password` now holds, and the earlier file names a key
   that is gone. A later rollback to a pre-rotation image
   flashes with the default key and leaves the controller on the old password:
   flash it with `--ota-key ota_password_previous` from then on.
7. Forget, when a rotated release is last-good and no pre-rotation image can
   run again: drop `ota_password_previous` from the KSOPS file, merge, and let
   Argo sync; `status` then lists `ota_password` alone.

`Authentication invalid` on a rotation flash means the key does not match the
running image: stop, re-read which version the controller reports, and pick the
key from the table.

### API key rotation

The controller accepts one API key, the one in the image it runs. It has two clients: the ingestor and the ESPHome
entry of Home Assistant. A new key therefore comes with a release, and both clients change after the controller has
started with it, never before. The same release carries a new OTA password; its steps are under
"OTA password rotation (#1009)" and are not repeated here. One session stays with the change from the flash to the end
of step 6 below.

**Between the flash and the switch of the ingestor the database gets nothing from the controller.** That is expected. The
controller goes on by itself with its climate law and its stored settings and program. But
`wait-for-firmware-version.sh`, the table of "6. The device decides", the sweep, the pin and the preflight read the
database, so none of them can judge the new image before the ingestor has the new key. Telemetry alerts may open.

| Field | Before the promotion | After it |
|---|---|---|
| `ESP32_API_KEY` in `verdify-app-secrets` | the old key | the new key |
| `ESP32_API_KEY_NEXT` in `verdify-app-secrets` | the new key | the new key, until step 8 drops it |
| `ota_password` in `verdify-firmware-ota` | the old password | the new password |
| `ota_password_next` in `verdify-firmware-ota` | the new password | gone |
| `ota_password_previous` in `verdify-firmware-ota` | not used here | the old password |

**How the ingestor changes.** Its Deployment names the staged field, by a one-line pull request in
`deploy/k8s/base/ingestor-deployment.yaml` (`key: ESP32_API_KEY` becomes `key: ESP32_API_KEY_NEXT`) and a whole sync. The
other way, to put the new value into `ESP32_API_KEY` and restart the pod, was not chosen. It needs a merge in the secret
bundle in the middle of the change, and a second one for the way back. If it merges early, any restart of the
ingestor cuts the link. With the reference both keys stay in place, and one command goes either way. A whole sync without
other changes took 2 to 3 minutes (2026-12-31), and the restart of the ingestor costs one to two minutes of readings.
The strategy stays `Recreate` with one replica, so there is never a second writer.

Set the variables of "Signed flash procedure" and define these two functions. The first is the fallback for a sync
that does not work:

```sh
ingestor_key() {    # the name of a field, never a value
  k patch deployment verdify-ingestor -p '{"spec":{"template":{"spec":{"containers":[{"name":"ingestor","env":[{"name":"ESP32_API_KEY","valueFrom":{"secretKeyRef":{"name":"verdify-app-secrets","key":"'"$1"'"}}}]}]}}}}'
}
ingestor_field() {  # the field that the live Deployment names
  k get deployment verdify-ingestor -o jsonpath='{.spec.template.spec.containers[?(@.name=="ingestor")].env[?(@.name=="ESP32_API_KEY")].valueFrom.secretKeyRef.key}{"\n"}'
}
```

#### Prepare, without contact with the controller

1. Stage both new values in the secret bundle, as inactive fields. `k describe secret verdify-app-secrets` and
   `k describe secret verdify-firmware-ota` show names and sizes only.
2. Build with both: `python3 scripts/firmware-release-job.py build --revision "$CAND_REV" --name JOB_NAME --api-key ESP32_API_KEY_NEXT --ota-key ota_password_next --submit`.
3. Verify both releases (step 1 of the signed flash). The receipt of the candidate must show
   `"api_input_field": "ESP32_API_KEY_NEXT"`. The running release must not show that field name, unless
   it is itself the release of an earlier rotation that was promoted.
4. Run credential parity with `--rotate-ota`. It does not compare the API key: only the receipt shows it.
5. Open the switch pull request and let its checks pass. Do not merge it yet.
6. Have the Home Assistant side ready. Its procedure is in the Home Assistant repository, in the ESPHome deploy guide
   under "Greenhouse key change". Load its two functions, `send_key` and `reload_entry`, and see that the entry is loaded
   and that no dialog for it is open.

#### The change

Keep the shell open to the end. Run the sync block of [laptop-operator.md](laptop-operator.md) section 2 in a subshell
(`bash`, then `exit`), because its `set -e` would close this one at the next failed command. Home Assistant's functions
run in a second shell, at the root of a clone of its repository.

1. **Merge the switch, close to the flash.** From this merge until step 5 is done, any other whole sync would switch the
   ingestor. So see first that `verdify-prod-dark` is Synced and Healthy at the newest `main` with no operation running,
   that no other release is on its way and that the image pull request stays open, and tell the others who sync. Then
   merge, and compare the two revisions:

   ```sh
   SWITCH_REV=FULL_SHA                          # the merge of the switch
   git fetch -q origin main
   BACK_REV=$(git rev-parse --verify "$SWITCH_REV^")    # main right before it: the ingestor with the old key
   d=$(mktemp -d)
   for r in "$BACK_REV" "$SWITCH_REV"; do mkdir "$d/$r"; git archive "$r" | tar -x -C "$d/$r"; kustomize build "$d/$r/deploy/k8s/overlays/prod" > "$d/$r.yaml"; done
   diff "$d/$BACK_REV.yaml" "$d/$SWITCH_REV.yaml"    # exactly one line: the key of the reference
   ```

   More than that line means that something else merged in between: revert the switch, release the other change, and begin
   again.
2. **Preflight, wet gate, save the way back, flash** (steps 3 to 5 of the signed flash). The flash uses the default OTA
   key, because the controller still runs the old password. Save the way back with `--ota-key ota_password_next`: it is
   needed only when the new image runs. Record U0, and the time right before the Job as T:

   ```sh
   T=$(date -u +%Y-%m-%dT%H:%M:%SZ)
   ```

3. **See which image runs,** from the ingestor's log, not from the database. First run `ingestor_field`: it must print
   `ESP32_API_KEY`, and the table below holds only then. If it prints `ESP32_API_KEY_NEXT`, somebody has synced already and
   the meaning is reversed: `Connected to ESP32` is the new image, `Invalid encryption key` the old one.
   The ingestor tries again every 30 seconds. Give it five minutes after the Job has ended:

   ```sh
   k logs deploy/verdify-ingestor -c ingestor --since-time="$T" | sed -nE 's/^([^ ]+) .*(Invalid encryption key|Connected to ESP32).*/\1 \2/p; t; s/^([^ ]+) .*ESP32 connection error.*/\1 other connection error/p' | tail -20
   ```

   | Log since T | Meaning | Next |
   |---|---|---|
   | `Invalid encryption key` at two or more times, 30 seconds apart, as the newest entries | The controller answers and refuses the old key: the new image runs. This is also the proof that the old key is refused. Save the lines | Step 4 |
   | `Connected to ESP32` as the newest entry, or the connection never broke | The old image runs | Do not switch a client. Read the `RV` rows of "6. The device decides". To end here: "Way back", point A. If `Invalid encryption key` stands anywhere since T, the new image ran and the controller went back by itself: point B without its flash |
   | Only other connection errors for five minutes | Dark: neither image answers | Do not switch a client. "Way back", point B |

4. **Switch both clients at once.** Neither waits for the other.
   - *Ingestor:* submit the whole sync at `SWITCH_REV` with the procedure of [laptop-operator.md](laptop-operator.md)
     section 2. If the sync fails or stops before it reaches the ingestor, do not repeat it blindly: run
     `ingestor_key ESP32_API_KEY_NEXT`. Git already says the same, so the next sync changes nothing.
   - *Home Assistant:* send it the new key from the field `ESP32_API_KEY_NEXT`, by its own procedure. It asks for a key only after it
     has met the refusal, so this can take some minutes.
5. **Prove both clients.** `k rollout status deployment/verdify-ingestor --timeout=180s`, then
   `bash scripts/wait-for-firmware-version.sh "$V" --timeout 300`. The table of "6. The device decides" holds from here, with its times counted
   from the ingestor's connection. `bash scripts/k3s-smoke.sh device-monitor` shows exactly one connection. In Home
   Assistant the entry is loaded and its readings carry a time after the restart.

   A client that had the new key and is refused, or an ingestor with the old key that connects, means that the
   controller went back to the old image by itself: go to "Way back", without the flash. If the ingestor is not connected 15
   minutes after the refusal of step 3, go back with the flash. The 15 minutes are a judgement call. The row there
   follows from what is live, not from the step that you were at.
6. **Post-flash checks, close-out and pin** (steps 7 and 8 of the signed flash). Count the times of the table from the
   ingestor's connection where that is later than B.
7. **Prove that the old OTA password is refused, once.** Do this before the promotion and after the wet gate, with the bytes
   that run already, so that an upload that is accepted by mistake changes nothing but the restart:

   ```sh
   python3 scripts/firmware-release-job.py flash --revision "$CAND_REV" --expected "$CAND_MANIFEST" --name JOB_NAME --submit
   k wait job/JOB_NAME --for=condition=Failed --timeout=660s
   k logs job/JOB_NAME -c flash-reviewed-artifact    # must say: Authentication invalid
   ```

   The variables of the preflight must still be exported. If the preflight refuses, wait until its cause is gone: no override here.
   The default key is still the old password here. The Job ends Failed, which is right: delete it by name. `uptime_s`
   goes on. If the upload is accepted, the password did not change: stop, and do not promote.
8. **Promote,** when all of the above has passed. Nothing is urgent here: the state before the promotion is stable, also
   through restarts and whole syncs, because `main` names the staged field. But make no default build in between, since it
   would carry the old key. The promotion needs a free moment for encrypted changes: ask the maintainer first
   whether encrypted files can merge now, and wait until they can.
   1. One change in the secret bundle: `ESP32_API_KEY` takes the value of `ESP32_API_KEY_NEXT`, which stays, and the OTA
      fields change as step 6 of the OTA rotation says. Record the commit before it as `OLD_SECRETS`,
      for the way back. The ingestor does not restart and notices nothing.
   2. After the sync of the Secrets, save the way back again, without `--ota-key`.
   3. Revert the switch pull request and sync the whole Application. The ingestor restarts and must connect: that proves
      that `ESP32_API_KEY` holds the new key. On `Invalid encryption key`, run `ingestor_key ESP32_API_KEY_NEXT`,
      and let nobody sync the Application until the value is corrected.
   4. When no workload names the staged field, drop it from the secret bundle. A pod whose field is missing does not start:

      ```sh
      k get deploy,statefulset,cronjob,job,pod -o json | jq -r '.items[] | select(.spec | tostring | contains("ESP32_API_KEY_NEXT")) | .kind + "/" + .metadata.name'
      ```

      It must print nothing but finished build Jobs of the rotation and their Pods.

#### Way back

The image goes first, then the clients: a client can only use the key of the image that runs. Send the old release as
"Rollback" says, with the OTA key of the table, which the commands there do not show. For B, C and D:

```sh
python3 scripts/firmware-release-job.py flash --revision "$RB_REV" --expected "$RB_MANIFEST" --ota-key ota_password_next --name JOB_NAME --submit
```

When the ingestor is not connected, the preflight refuses for stale telemetry. Then put the written override of
"Rollback" before this command, or send the saved file when the helper cannot run.

**Choose the row by what is live.** First the promotion: `k describe secret verdify-firmware-ota` shows names and sizes
only. If it does not list `ota_password_next`, the promotion has synced: row E, whatever `ingestor_field` prints. If the
promotion is merged but has not synced, wait for the sync, then take row E. Only before that choose between A and D, by the
field that `ingestor_field` prints and by whether Home Assistant answered `reauth_successful`. If only Home Assistant is
switched, take row B for the ingestor and row D for Home Assistant. If the controller went back by itself, the same row
holds without the flash.

| Point | State | OTA key of the flash | Ingestor afterwards | Home Assistant afterwards |
|---|---|---|---|---|
| A | The switch is merged, and the new image never ran | no flash | Nothing, if `ingestor_field` prints `ESP32_API_KEY`; otherwise `ingestor_key ESP32_API_KEY`. Revert the switch pull request | Nothing |
| B | The new image runs, or the controller is dark, and no client is switched | `ota_password_next` | Nothing: it connects by itself within a minute or two. Revert the switch pull request | `reload_entry`, no key |
| C | The ingestor is switched, Home Assistant is not | `ota_password_next` | Back to `ESP32_API_KEY` | `reload_entry`, no key |
| D | Both are switched, no promotion | `ota_password_next` | Back to `ESP32_API_KEY` | Send the old key from `ESP32_API_KEY` |
| E | After the promotion | default | First the Secrets, then the pod: below | Send the old key from `ESP32_API_KEY` as it was at `OLD_SECRETS` |

**See that the old image runs** before you touch a client. An ingestor with the old key connects by itself. An ingestor
with the new key logs `Invalid encryption key`. `Authentication invalid` on this flash in the dark case can mean that the
old image is still there. This is the one exception to "Stop retrying" in the table under "Rollback": wait 120 s and
try once with the default key. If that is refused too, stop and report.

**The ingestor back to `ESP32_API_KEY` (C and D).** Submit the whole sync at `BACK_REV`, then revert the switch pull request, so
that `main` says the same. If anything else has merged after the switch, revert first and sync at that merge instead,
because `BACK_REV` would take the other change back as well. When the sync does not work, `ingestor_key ESP32_API_KEY` and
the revert do the same. Until the revert is merged, a whole sync of `main` would cut the ingestor off again.

**After the promotion (E).** The flash does not wait for the Secrets: the controller goes on by itself meanwhile. After it, make one
change in the secret bundle that gives `ESP32_API_KEY`, `ota_password` and `ota_password_next` the values they had at
`OLD_SECRETS`, and `ESP32_API_KEY_NEXT` the new key. A plain `git revert` works only while nothing else has changed
the encrypted files. After its sync, restart the ingestor:

- the switch is already reverted: `k rollout restart deployment/verdify-ingestor`;
- it is not: `ingestor_key ESP32_API_KEY`, and revert the switch.

If no encrypted file can merge at that moment, the ingestor stays disconnected until one can. So promote only when all
checks have passed.

**Afterwards,** for B to E: `wait-for-firmware-version.sh "$RV"`, the sweep, `device-monitor`, the pin back to `$RV`, and readings in
Home Assistant with a new time. The controller answers to the old password again. `ota_password` holds it, so a later
flash uses the default key; at E that is true only after the change in the secret bundle has synced, and until then the
key is `ota_password_previous`. The staged values stay, and the signed release can be sent again.

### Rollback

Roll back on evidence, never on a clock: an attempt marks the running image valid
and erases its fallback slot, so a speculative one gives up any automatic revert.

| Trigger | Threshold |
|---|---|
| Crash | `reset_reason` Task WDT, Guru/Panic, Interrupt WDT or Other WDT |
| Resets | Two or more further resets in 30 minutes, or a Software reset in the first 60 minutes. The controller never reboots for a lost network or API client (`reboot_timeout: 0s`), so a silence before a Software reset does not explain it. One Power-on, Brown-out or External reset is site power or a person: confirm the relays read OFF, re-baseline B, and roll back only if it repeats |
| Heap | `heap_bytes` under 30 KB on 3 consecutive rows, or largest block under 16 KB on 5, after uptime 300 s. Under 15 KB on any row in the first 60 minutes |
| Loop | Two consecutive `heap_profile` lines with `floor=FAIL`, `loop_15m_overruns` above 0 or `loop_15m_max` above 250 ms |
| Probes | `active_probe_count` below its pre-flash value for 10 minutes. `temp_avg` or `rh_avg` NULL for 5 minutes after B+10 |
| Temperature | `temp_avg` under 55 F, or under 58 F for 10 minutes. If both heaters read ON, get a person instead: a reboot will not help |
| Heat | Both heaters off for 10 minutes with `temp_target_delta_f` under -3 |
| Water | An ON edge on a drip, fertilizer, south or west relay under a no-water rule: send the Stop first (Stop all water, or a `stop` row in `irrigation_command` from an unattended session), then roll back |
| Log | `Blocked ungranted`, `Blocked center_mister`, `Mister watchdog`, `Heap-guard` (builds up to 1b062c2f), `No probe answered` or `No indoor temperature and no outdoor reading` |
| Sweep | A FAIL that survives one re-run with the device connected |
| Dark | No diagnostics row for 10 minutes in the first hour, or 30 minutes after it, with the ingestor heartbeat fresh and the ingestor retrying |

An unattended session sends the Stop as a direct row, because the operator API admits
only the dashboard's server: `scripts/verdify-db.sh prod --write -c "INSERT INTO
public.irrigation_command (kind, source, actor, reason) VALUES ('stop', 'system',
'flash-operator', 'post-flash water check') RETURNING command_id, status"`. `source` must
match the actor pattern or the ingestor drops the row. Read it back within 30 s: status
`sent`, and an OFF row for each relay in `args.relays_on`. A Stop needs a connected
writer, disables nothing and does not cover L11 fog.

Telemetry silence inside those limits is not a trigger. No attempt runs while
somebody works on the network. Confirm no flasher Job is active, read the wet gate
(advisory here: down telemetry must not delay a needed rollback), then use the
flasher Job, under a new name per attempt. Keep the variables of step 3 exported:
the release that goes back is its own rollback file. In a new session, set them again.

```sh
k get jobs -l app.kubernetes.io/component=firmware-flasher
python3 scripts/firmware-release-job.py flash --revision "$RB_REV" --expected "$RB_MANIFEST" --name JOB_NAME --submit
bash scripts/wait-for-firmware-version.sh "$RV" --timeout 300
bash scripts/sensor-health-sweep.sh --since '5 minutes' --expected-fw "$RV"
bash scripts/k3s-smoke.sh device-monitor
python3 scripts/firmware-release-job.py pin --firmware-version "$RV" --submit
```

`flash --submit` runs the preflight here too. The fault that you roll back for can be what it refuses: an open
critical alert, or stale telemetry. Then say why in writing, for this command only. The preflight records it in
`alert_log`:

```sh
ALLOW_FIRMWARE_DEPLOY_GUARD_OVERRIDE=1 FIRMWARE_DEPLOY_OVERRIDE_REASON='WHICH TRIGGER, AND WHAT IT READ' \
python3 scripts/firmware-release-job.py flash --revision "$RB_REV" --expected "$RB_MANIFEST" --name JOB_NAME --submit
```

**When the helper cannot run at all** (the database does not answer, no usable clone, the rollback file is lost, or it
asks to sync the release tooling because production is older than the clone), send the
file that step 5 saved: `k create -f PRIVATE_DIR/way-back.json`. It skips the source check and the preflight, so it
is for this case only and only for the release that ran before; its source was checked when it was saved. The Job
itself still refuses a withdrawn release, a wrong signature and changed bytes. Its fixed name lets it be sent once.
To retry by the table below, once that Job is terminal and 120 s have passed, change only the name:
`sed 's/WAY_BACK_JOB_NAME/NEW_NAME/' PRIVATE_DIR/way-back.json | k create -f -`.
Write the reason down afterwards, because nothing recorded it.

**The second network card fails.** A flash pod that gets no card, or finds no node with the label, stays `Pending`, and
nothing was sent. `k describe pod -l job-name=JOB_NAME` names the cause: `FailedCreatePodSandBox` or `FailedScheduling`.
The Job fails at its 600 s deadline and its pod goes with it; `k get events --sort-by=.lastTimestamp` still has the
cause. For a candidate, repair the cause and start again at the wet gate: nothing is urgent. Only for a rollback that
cannot wait, send the saved file through the gateway, as before the card existed. An internet line that changes can cut
this upload. First let the stuck Job end, or delete it while its pod is still `Pending`: a running pod can be in the
middle of an upload. Then see that its pod is gone:

```sh
k get pod -l job-name=JOB_NAME    # Pending: k delete job JOB_NAME. Any other phase: leave it alone
k get pod -l job-name=JOB_NAME    # must find nothing
jq '.metadata.name = "NEW_NAME" | del(.spec.template.metadata.annotations["k8s.v1.cni.cncf.io/networks"], .spec.template.spec.nodeSelector["verdify.io/firmware-network-ready"])' PRIVATE_DIR/way-back.json | k create -f -
```

A release from outside `main` can go back only while `way-back-releases.json` on `main` names it. Add it by pull
request before it is needed, never during a fault, and remove it when a newer release has taken its place.

Read a failed attempt with `k logs job/JOB_NAME -c flash-reviewed-artifact`; the
final "OTA transport failed" is generic and the lines before it give the cause.

| Log line | Meaning | Action |
|---|---|---|
| `Connecting to ... port 3232 failed` | Listener not up: booting, crash loop or Wi-Fi | Retry after spacing |
| `receiving version response: timed out` | Accepted but not served: another client or a wedged loop | Retry after spacing |
| `Authentication invalid` | OTA password mismatch | Stop retrying. Report |

Space attempts at least 120 s after the previous Job is terminal, because each
authenticated attempt blocks the control loop. A failed attempt never writes the
running slot. Cap at 30 minutes, which spans a safe-mode window, then stop and tell
the owner. A Wi-Fi mismatch cannot be reached this way: the 2026-10-01 recovery needed a
temporary WLAN change under the network write lock. Roll back at most once, and keep the
failed release's evidence and its PVC directory. Rolling back to pre-engine firmware
makes the ingestor write `irr_engine` false on the reconnect and fall back to the L01
bridge, so L01 runs and every wet line stops through it, while other runs, clear-fault
and the bursts answer `unavailable`.
