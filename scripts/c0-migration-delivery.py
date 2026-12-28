"""Owning-runner C0 delivery: exact contract, atomic transition, readback.

The normal runner delegates before bootstrap when its inventory includes any
C0 migration. There is no per-file fallback and no contract-generation mode.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("c0_boundary_transition", ROOT / "scripts/c0-boundary-transition.py")
transition = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(transition)
CORE_SQL = """BEGIN READ ONLY;
SET LOCAL statement_timeout = '30s';
SELECT jsonb_build_object(
    'timescale', EXISTS(SELECT 1 FROM pg_catalog.pg_extension WHERE extname='timescaledb'),
    'timescale_version', (SELECT extversion FROM pg_catalog.pg_extension WHERE extname='timescaledb'),
    'core', to_regclass('public.climate') IS NOT NULL
        AND to_regclass('public.setpoint_changes') IS NOT NULL
        AND to_regclass('public.equipment_state') IS NOT NULL);
COMMIT;"""
LEDGER_SQL = """BEGIN READ ONLY;
SET LOCAL statement_timeout = '30s';
SELECT coalesce(jsonb_agg(jsonb_build_object('source',source,'filename',filename,
    'seq',seq,'sha256',sha256,'stamp_method',stamp_method) ORDER BY source,filename),'[]')
FROM public.schema_migrations;
COMMIT;"""
SUCCESSOR_249 = "249-observed-minute-runtime-write-grant.sql"
SUCCESSOR_249_SHA256 = "9f1ad8a9c9b721bbfdce8696a59c260a510f90eff34b4a202f99c60e0d9855ab"
SUCCESSOR_249_DIGESTS = {
    "verdify_api_runtime_login": "8b895d1a4dcf403098fcfa8dc9645ed330e7b43ae8b08128456692cd0a89105a",
    "verdify_ingestor_runtime_login": "2556baed8f07bb9d9537b963e7749610004b32814e71666a8d12ae2177908cd2",
}
SUCCESSOR_254 = "254-post-253-ordinary-login-attestation.sql"
SUCCESSOR_254_DIGESTS = {
    "verdify_api_runtime_login": "9b5e6841cebc95cff6020f1a899e65c1f504d927844f66f7045ecfb1eef23451",
    "verdify_ingestor_runtime_login": "52c1d03192df977396e4e61075616ee18ecb66c6b771005261c510980e97adc3",
}
SUCCESSOR_255 = "255-fixed-panel-crop-assignment-lineage.sql"
SUCCESSOR_255_SHA256 = "c9276c02fa7641f37bad82b1d7fb829aba81c143d16d514606c5b6f6b8facd7b"
SUCCESSOR_255_DIGESTS = {
    "verdify_api_runtime_login": "a52e94f2b6fdecf792cfa819a33f6cd4a950d1076fec1895e9870a63b362cf62",
    "verdify_ingestor_runtime_login": "5bdcd842aa593e15f7d33f4f335dfac0278adc62a0ea929b2590880adbf24c8d",
}
SUCCESSOR_256 = "256-experiment-v2-end-study-recovery-completion.sql"
SUCCESSOR_256_SHA256 = "b35ed01468ef505dc46b035b6b3c15ee57ba96d6600183ffd98b9975d4fffe0f"
SUCCESSOR_256_DIGESTS = {
    "verdify_api_runtime_login": "7c8b0d3f8dcfa8552068ca8373e0f394aafb3c27aab1fda72c7eebd3083c904a",
    "verdify_ingestor_runtime_login": "7783f5d743751224ae157fe063941c76e00167a0208cd233150a9b68b06633fa",
}
SUCCESSOR_257 = "257-route-only-crop-band-publication.sql"
SUCCESSOR_257_SHA256 = "48dc31ad941bc55a353e9a3514692f20e64e11806faca6d83a19aa771b0e1ac4"
SUCCESSOR_257_DIGESTS = {
    "verdify_api_runtime_login": "444063bd61ccb69f02888ede5f2c2338d7882b954af7141e267cdb53b4ed9c7e",
    "verdify_ingestor_runtime_login": "86660529322d02ce6e735d329f6c5e320eeb53f9a8b2890a9a285eaf852f88f5",
}
SUCCESSOR_258 = "258-mcp-runtime-inert-roles.sql"
SUCCESSOR_258_SHA256 = "5558c4be0d3624ccd5821d2e0231b4625feaa64a6657e5fe53ca67b79d55e78e"
# Reserving two NOLOGIN roles grants nothing to either existing runtime.  The
# predecessor receipts must remain exact until a separately sealed cutover.
SUCCESSOR_258_DIGESTS = SUCCESSOR_257_DIGESTS
SUCCESSOR_259 = "259-mcp-ordinary-runtime-boundary.sql"
SUCCESSOR_259_SHA256 = "5eb45e7264eb28d05aa30acab76bd571d7a5e7466f51b9a877fcea0beab13054"
SUCCESSOR_259_DIGESTS = {
    "verdify_api_runtime_login": "edb663118ffc9c5fc2a6e00a9525433fdec92faebf071943c5e5feed4bbc5524",
    "verdify_ingestor_runtime_login": "9349738c72983658a23f17ba1435c2fc42e2392ac58c35c34365a93c96345915",
}
SUCCESSOR_259_MCP_DIGEST = "c8b68f940995824e9dfbe6334f7c66ac38952fa2efd9423682dc2b9cd4542ba8"
SUCCESSOR_260 = "260-restore-climate-action-daily-scorecard.sql"
SUCCESSOR_260_SHA256 = "3f1b1d0c7c055db75f008ab171ec505665ec2df14e918c2845dfbce3ff98cb80"
SUCCESSOR_260_DIGESTS = SUCCESSOR_259_DIGESTS
SUCCESSOR_260_MCP_DIGEST = "c61838a50ec877274a1d6a90a4a0b0f7e6d7c879e3f08a6421cefac56aa21fb5"
SUCCESSOR_261 = "261-outcome-kpi-ordinary-acl.sql"
SUCCESSOR_261_SHA256 = "159d67ec9e34ec386a9e8bda5d57fbaf76243c5ce1f11dd276927c9834d86896"
SUCCESSOR_261_DIGESTS = {
    "verdify_api_runtime_login": "d259673dee68b8eefc6e4b164f82412c78587ea5043715e410ea199db4a553c2",
    "verdify_ingestor_runtime_login": "2fe7dfba3f23e1c1b053b8f5d245319072546d93f40f6643902f1bdf4c7e2a97",
}
SUCCESSOR_261_MCP_DIGEST = "116b10bdf81496423026f3c467a9c10aa6b2767867cb428e03271c71a34393fe"
SUCCESSOR_262 = "262-fixed-panel-native-callback-ledger.sql"
SUCCESSOR_262_SHA256 = "6b9ebfb1ee429fac2a31c07253014ccfbc1832e08307f7f0e0aad867fc46020e"
SUCCESSOR_262_DIGESTS = {
    "verdify_api_runtime_login": "fcedb02292df921dcc0f106e41ee53338065a16c6b8ed8e58780c544bd03551b",
    "verdify_ingestor_runtime_login": "1ee6b4aa40eb9e56c7ab90ebb18cc6c2cb094a0e5d67092c8c406f72fc321fbc",
}
SUCCESSOR_262_MCP_DIGEST = "c34f6091839412a8578c1061a0bddae987fe65d8cf8cf5551fddca63924cfff3"
SUCCESSOR_263 = "263-mcp-timescale-chunk-boundary-digest.sql"
SUCCESSOR_263_SHA256 = "9f5fa53cde76224b06865095bfd9a531aadae058f6ca13e50e74ecd95ad5770b"
SUCCESSOR_263_DIGESTS = SUCCESSOR_262_DIGESTS
SUCCESSOR_263_MCP_DIGEST = "81836c70a76578da82b77899da5d1cafee4597ea819e35ee68a3fd6cf669fa45"
SUCCESSOR_264 = "264-facility-safe-closure-startup-handoff.sql"
SUCCESSOR_264_SHA256 = "406f284c941e599d142c336ce0a9afec1efd46d108d06c2f8069d0a08d7b1dc3"
# The closure attestation is executable only by the experiment component duty;
# it changes no ordinary API, ingestor, or MCP login boundary.
SUCCESSOR_264_DIGESTS = SUCCESSOR_263_DIGESTS
SUCCESSOR_264_MCP_DIGEST = SUCCESSOR_263_MCP_DIGEST
# Exact265 source and ordinary successors qualified in the rolled-back production
# transaction. Private UUID objects grant no PUBLIC/MCP duty; MCP stays264 exact.
SUCCESSOR_265 = "265-idempotent-climate-source-events.sql"
SUCCESSOR_265_SHA256 = "f7bded636fd1d98ef37a192ecf4fdd085585ac3a0ceadb388d1330edea067ae2"
SUCCESSOR_265_DIGESTS = {
    "verdify_api_runtime_login": "0f166e52d683519ed94cd72d1b074c3e0aed85aa404299220fe85d4bf8235b38",
    "verdify_ingestor_runtime_login": "582eed065ddcd463d8542af6f0184b7e90780ce0f28c42360a0e494fb396489d",
}
SUCCESSOR_265_MCP_DIGEST = SUCCESSOR_264_MCP_DIGEST
# Exact insertion-copy repair qualified against two independent disposable clones.
SUCCESSOR_266 = "266-climate-integral-json-insertion.sql"
SUCCESSOR_266_SHA256 = "742a99ba133dee5cbcba5bd2d7f80b5902da51ec0455b992170c89b9f4bf7526"
SUCCESSOR_266_DIGESTS = {
    "verdify_api_runtime_login": "5bb375800baf2e61d29da1e1327b49c090da4a3e53656b1fbf5cf839bfff5e43",
    "verdify_ingestor_runtime_login": "17287481525f6e831d9d2a55cedfc27af3c9c320f8f196ae9a0d976feb5ed19a",
}
SUCCESSOR_266_MCP_DIGEST = SUCCESSOR_265_MCP_DIGEST
# Five insert-only observational kinds qualified on two independent restored clones.
SUCCESSOR_267 = "267-idempotent-observational-source-events.sql"
SUCCESSOR_267_SHA256 = "39be9b39cf782b8cf815078d50f8fa8cd838f017584e91e5dbcb50669b8a8735"
SUCCESSOR_267_DIGESTS = {
    "verdify_api_runtime_login": "fe79f986d58ba6deec513312441b5ba5d579168d3e7e28d5721bb5771150af81",
    "verdify_ingestor_runtime_login": "15e4eff5d86ff58bf3fc98075dfc4613b5fd2a418bf3be9251fd7e6b1634a96e",
}
SUCCESSOR_267_MCP_DIGEST = SUCCESSOR_266_MCP_DIGEST
# Six independent normal duties preserve all three sealed267 boundaries.
# Exact268 guard/source bytes qualified on the isolated restored role fixture.
SUCCESSOR_268 = "268-six-runtime-workload-role-boundaries.sql"
SUCCESSOR_268_SHA256 = "aed9c4e562ff0420e315d14211224d1fff6469b9e0d2a541aedbc0bc562447e0"
SUCCESSOR_268_DIGESTS = SUCCESSOR_267_DIGESTS
SUCCESSOR_268_MCP_DIGEST = SUCCESSOR_267_MCP_DIGEST
# Crop topology read projections preserve the same three sealed267 boundaries.
SUCCESSOR_269 = "269-lab-crop-zone-topology-projections.sql"
SUCCESSOR_269_SHA256 = "2540c20810b07fa42e73200d120d3b753b9b36860b029a49b8db1b4a7283475d"
SUCCESSOR_269_DIGESTS = SUCCESSOR_268_DIGESTS
SUCCESSOR_269_MCP_DIGEST = SUCCESSOR_268_MCP_DIGEST
# Exact270 body successor catalog projection; actual adoption remains atomic.
SUCCESSOR_270 = "270-facility-safe-ops-projection.sql"
SUCCESSOR_270_SHA256 = "672d1afa92e37f243d5893fbd57cd2b84e86ea19c1c79d3975c04dfd39663532"
SUCCESSOR_270_DIGESTS = {
    "verdify_api_runtime_login": "ad619765f93959500d7ed438f90000ceaf614b2f744553d4a4e269a7b15103d3",
    "verdify_ingestor_runtime_login": "8bf588e5381e236f68aabc6672f61d982321a444f418973089d6a10a5a1efcf6",
}
SUCCESSOR_270_MCP_DIGEST = SUCCESSOR_269_MCP_DIGEST
SUCCESSOR_271 = "271-legacy-band-trace-deprecation.sql"
SUCCESSOR_271_SHA256 = "8ddc650184a178b59102c46a6cf1c6b706578ce08d6680294a425694397f7642"
SUCCESSOR_271_DIGESTS = {
    "verdify_api_runtime_login": "ad619765f93959500d7ed438f90000ceaf614b2f744553d4a4e269a7b15103d3",
    "verdify_ingestor_runtime_login": "8bf588e5381e236f68aabc6672f61d982321a444f418973089d6a10a5a1efcf6",
}
SUCCESSOR_271_MCP_DIGEST = "81836c70a76578da82b77899da5d1cafee4597ea819e35ee68a3fd6cf669fa45"
SUCCESSOR_272 = "272-current-climate-scorecard-snapshot.sql"
SUCCESSOR_272_SHA256 = "ca2e6cd2ae157aa6ebdda58964fc3eb52cbdde70d7c69f158fa0eef6294d19aa"
SUCCESSOR_272_DIGESTS = {
    "verdify_api_runtime_login": "751699a763970db4179a7f001f697620e649efb09302b911d25650743850badc",
    "verdify_ingestor_runtime_login": "a25d6b81b70be3b7b61a9a2e3725451adb59ecb409850f209867180cc7dc892f",
}
SUCCESSOR_272_MCP_DIGEST = "fb8c7119f87cd66451805470c018566759962949e653554cc4c0c1a063e4787a"
SUCCESSOR_273 = "273-native-route-measurement-reader.sql"
SUCCESSOR_273_SHA256 = "a0e4fe7bea3d27ea0d4218c5d423707e19b821e2684d5884c1280b03f78df76a"
SUCCESSOR_273_DIGESTS = {
    "verdify_api_runtime_login": "aef9e39647d84c313d76795f15b382eb5ebccb5828eecac83e73cbb97002e10e",
    "verdify_ingestor_runtime_login": "98e59209b41ba7a445150fde66be889bdc98689c43c80aa8bc5d0c3f7a677ef7",
}
SUCCESSOR_273_MCP_DIGEST = "79e5bd322c1b9c60104c26b82b3d302d89fda26366031f7871f697f3c97ccf4b"
SUCCESSOR_274 = "274-qualified-physical-crop-band-publication.sql"
SUCCESSOR_274_SHA256 = "0b939df1a79e3ce71835e59aedb5d1898805cd43cae72b79fa905f77067a8e4f"
SUCCESSOR_274_DIGESTS = {
    "verdify_api_runtime_login": "67bb961f69e72f8d59f8d38dce96201682b1fb8fb40d423071c987b075cf994e",
    "verdify_ingestor_runtime_login": "126f95dc75242a126579331fadf711f0c1e8e408d20ec7cd94e3d1e27a0dcf75",
}
SUCCESSOR_274_MCP_DIGEST = "7083e4d43044e7f2b0150b58fa3cc8cc45c599a68b1f3cafaf9242e0f0f79e68"
# Exact function-local jit=off source and ordinary receipt successors qualified
# in the rolled-back production-native transaction; MCP remains 274 exact.
SUCCESSOR_275 = "275-lighting-minutes-policy-bounded-jit.sql"
SUCCESSOR_275_SHA256 = "f4f8da110236461680f41770bad766a7e28b1a6db1982ecc632e93930a375dc4"
SUCCESSOR_275_DIGESTS = {
    "verdify_api_runtime_login": "5091627a4dfd40c679ed4e2c0729cde507f705ab9c45c1e2eb82b42d29634bba",
    "verdify_ingestor_runtime_login": "8690d5fc25a742cdd4abbbb940b0f000f708ef567e5ff301fbfd3d27f449a743",
}
SUCCESSOR_275_MCP_DIGEST = SUCCESSOR_274_MCP_DIGEST
# Qualified276 adds only the two maintenance duties; all three ordinary seals
# remain exactly275. Register its immutable source and explicit receipt profile.
SUCCESSOR_276 = "276-ordinary-maintenance-runtime-boundaries.sql"
SUCCESSOR_276_SHA256 = "7509d3f84e64c92ef0539be15c3a64c4fb60f9f84bb2e053b4246d9ae4331764"
SUCCESSOR_276_DIGESTS = SUCCESSOR_275_DIGESTS
SUCCESSOR_276_MCP_DIGEST = SUCCESSOR_275_MCP_DIGEST
# Exact getter replacement measured in a rolled-back production transaction.
# Keep this successor in the historical-backfill audit's unapplied set;
# its getter/receipt transition must never be pre-stamped by baseline history.
# It changes only the MCP function-source seal; ordinary API/ingestor stay276.
SUCCESSOR_277 = "277-realized-solar-night-readback-timeline.sql"
SUCCESSOR_277_SHA256 = "a8a0bc063bd655d2e96dd3d424768169edb4ea714c7a1b51dca2b41cc39b29a1"
SUCCESSOR_277_DIGESTS = SUCCESSOR_276_DIGESTS
SUCCESSOR_277_MCP_DIGEST = "1cd20508c9196bf9758d7df40ae699e6b83aefccb91a4c5242492f7993f6eb02"
# Exact278 changes only Grafana login defaults. Native rollback qualification
# preserves all three protected277 seals; no receipt is regenerated.
SUCCESSOR_278 = "278-grafana-public-saved-query-bounds.sql"
SUCCESSOR_278_SHA256 = "3ba5b19da2695d6656cfd5174dac0028eba917738f5498b83af0914ec5d86312"
SUCCESSOR_278_DIGESTS = SUCCESSOR_277_DIGESTS
SUCCESSOR_278_MCP_DIGEST = SUCCESSOR_277_MCP_DIGEST
# Exact279 source-qualified diagnostic view successor, measured natively with rollback.
SUCCESSOR_279 = "279-authentic-meter-source-clock-consumers.sql"
SUCCESSOR_279_SHA256 = "e610493bc9c8b9ec376b520e0c304f7bbd9f4d73d6d98e765e54408758eb3114"
SUCCESSOR_279_DIGESTS = {
    "verdify_api_runtime_login": "9904555fb62c32503b99cd3cd447c4412afd0451782d7216cf7a21557339357e",
    "verdify_ingestor_runtime_login": "0e03e19dd7ceaf65c54e14d8fa38dacffa8472e2173d0d7f41a6a03ea758d8f7",
}
SUCCESSOR_279_MCP_DIGEST = SUCCESSOR_278_MCP_DIGEST
# Exact280 (VD-30) desired state and activity log. Its grants move all three
# ordinary seals; the rolled-back native qualification proves each successor.
SUCCESSOR_280 = "280-desired-state-activity-log.sql"
SUCCESSOR_280_SHA256 = "44531a0c3a9ddd48f64ce639f9f9f1c2d0f948960ba65a68943d5947881b8bfe"
SUCCESSOR_280_DIGESTS = {
    "verdify_api_runtime_login": "af3647c841270c17097fd00c5d27d8dd6b46413a15838f08fd5b6cbbcda343d7",
    "verdify_ingestor_runtime_login": "4697e11eb2e66a73f727304df3419d3dd4635199bc346ba5e62cfe2f2a194103",
}
SUCCESSOR_280_MCP_DIGEST = "685212a93b79c980c422db5baacb8f61309af392a9a7a8e9a46baf8e55fde291"
# Exact281 (VD-39, M4) minutes by zone. Its view and reader grants move all
# three ordinary seals; the rolled-back native qualification, with 280 applied
# first in the same session, proves each successor.
SUCCESSOR_281 = "281-irrigation-minutes-by-zone.sql"
SUCCESSOR_281_SHA256 = "45a6d18db74d6ae5f3744049b77a91f9fc243a099483949eb369a6a0e8d2f3f8"
SUCCESSOR_281_DIGESTS = {
    "verdify_api_runtime_login": "aa226e5fb29a9aa0548c597ef718236d0d83737cb23c322920977a9655958dc7",
    "verdify_ingestor_runtime_login": "2449cf2fc05464a4deedb5f78de6da6d3208c870dd9f841133d3c8fe5f0513db",
}
SUCCESSOR_281_MCP_DIGEST = "9cb30130e47e95af13af14f2fc08c89e2422e89e14bd3b448e4448849ab194b3"
# Exact282 (VD-66, M2): the dashboard login and its sessions. It grants only on
# the objects it creates, so all three seals stay 281's, as 276's duties kept
# 275's; the rolled-back native qualification, with 280 and 281 applied first in
# the same session, proves it.
SUCCESSOR_282 = "282-dashboard-runtime-login.sql"
SUCCESSOR_282_SHA256 = "b58f0df3b66f79dc968aee502d41b4860e269285c5369dc0a06273c44908377a"
SUCCESSOR_282_DIGESTS = SUCCESSOR_281_DIGESTS
SUCCESSOR_282_MCP_DIGEST = SUCCESSOR_281_MCP_DIGEST
# Exact283 (VD-38, M3): the irrigation tables, seeds and grants. Its grants reach
# 282's dashboard duty on relations the ingestor reads, so both ordinary seals
# hash that duty's production OID: only a rolled-back native qualification run
# once 282 is applied measures them (no --apply-first). Its fixture records
# whether these values are that measurement or still the pre-R0 projection.
SUCCESSOR_283 = "283-irrigation-tables.sql"
SUCCESSOR_283_SHA256 = "0b07a5042edc29cb90da4c800da6514e47517240d765c0da0217b68cc7fe92c2"
SUCCESSOR_283_DIGESTS = {
    "verdify_api_runtime_login": "030df35ca3b0bc8b94de5f394f96c2292674b2df58aea2d46990c53ad3bd1ad7",
    "verdify_ingestor_runtime_login": "c03d427cbbf327c8843496c744d718e1fca70c1e6d98963022ac87e308954096",
}
SUCCESSOR_283_MCP_DIGEST = "6cab4f0f09eef201254ba2ea858f514c9476f0a58954ed09762320cce919893e"
# Exact284 (VD-74, M2b): the dashboard login's grants on existing objects. They move
# both ordinary seals, which hash the dashboard duty's production OID, and leave the
# MCP seal at 283's: only a rolled-back native qualification run once 282 is applied
# measures them. Its fixture records whether these values are that measurement or
# still 283's stand-ins.
SUCCESSOR_284 = "284-dashboard-runtime-grants.sql"
SUCCESSOR_284_SHA256 = "559d8260ec7138a3bec502f7b29f50587f6a752cc5144fa31e15b406c4ddcaf4"
SUCCESSOR_284_DIGESTS = {
    "verdify_api_runtime_login": "03d2a7ce5efd2eecee965672175585bad43194b5fea85d99739efe70e01a81a8",
    "verdify_ingestor_runtime_login": "c571ff1bdc212ca84815718406aaa6b7242ba9f86a2727d3855168dcd4ed81ad",
}
SUCCESSOR_284_MCP_DIGEST = SUCCESSOR_283_MCP_DIGEST
# Exact285 (VD-56, M6): v_daily_scorecard, granted to the dashboard duty alone. Neither digest
# takes in a relation only that duty can read, so all three seals should stay 284's. These are
# 284's values as stand-ins until a rolled-back native qualification measures 285; its fixture
# records which they are.
SUCCESSOR_285 = "285-daily-scorecard-view.sql"
SUCCESSOR_285_SHA256 = "89db770e96f030d2836fe033dce035e8c244d7b08a52c7f6ac378f5526c9ca77"
SUCCESSOR_285_DIGESTS = SUCCESSOR_284_DIGESTS
SUCCESSOR_285_MCP_DIGEST = SUCCESSOR_284_MCP_DIGEST
# Exact286 (VD-33, #1149): the lighting policy functions ignore manual rows. Both
# functions are in the ordinary digest's helper closure, which hashes their source,
# so the api and ingestor seals move, as 275's jit change did; the MCP digest takes
# in neither, so its seal stays 285's. The rolled-back native qualification measured them.
SUCCESSOR_286 = "286-lighting-policy-ignores-manual.sql"
SUCCESSOR_286_SHA256 = "6bacb419d3aa6d1d16f05c5a1d451f78001db1cedf3315539853f69bf3144eee"
SUCCESSOR_286_DIGESTS = {
    "verdify_api_runtime_login": "6b43af2ab8da8871469a379b1c322ade82481a92a7d32300381ea5e60fd2dd8c",
    "verdify_ingestor_runtime_login": "6b0c82221c3d826a83b8c7a5cd674c23d4bc39ee9c9912a9aaa5bae0d90dbdcc",
}
SUCCESSOR_286_MCP_DIGEST = SUCCESSOR_285_MCP_DIGEST
# Exact287 (#1120): the high_wind forecast rule is disabled. Data only, and neither digest
# hashes table rows, so all three seals stay 286's. The rolled-back native qualification
# measured them.
SUCCESSOR_287 = "287-retire-high-wind-rule.sql"
SUCCESSOR_287_SHA256 = "c95444af3859465b89b6d3659de6aad2b91a00ade552ecfdca3072beec516933"
SUCCESSOR_287_DIGESTS = SUCCESSOR_286_DIGESTS
SUCCESSOR_287_MCP_DIGEST = SUCCESSOR_286_MCP_DIGEST
# Exact288 (#1278): the four equipment.irrigation_* registry rows and the two climate rows the
# Home Assistant trim ended are retired. Data only, and neither digest hashes table rows, so all
# three seals stay 287's. The rolled-back native qualification measures them.
SUCCESSOR_288 = "288-retire-irrigation-registry-rows.sql"
SUCCESSOR_288_SHA256 = "124d2b86136db77eb453fb854485cb2248a994e55dd12711c2b833b9c54245f2"
SUCCESSOR_288_DIGESTS = SUCCESSOR_287_DIGESTS
SUCCESSOR_288_MCP_DIGEST = SUCCESSOR_287_MCP_DIGEST
# Exact289 (#1120): alert_silence, its two soil silences and the ingestor duty's SELECT. That ACL
# entry puts the table in both ordinary digests, so the api and ingestor seals move and both
# receipts are re-sealed; the MCP digest takes in no ingestor entry, so its seal stays 288's. These
# are a read-only projection on production at exact288 until the rolled-back native qualification
# measures them; its fixture records which they are.
SUCCESSOR_289 = "289-alert-silences.sql"
SUCCESSOR_289_SHA256 = "e9173348a9476a69b6ca7285cdfd1e14820ac00af373fa37f6b0e32104314475"
SUCCESSOR_289_DIGESTS = {
    "verdify_api_runtime_login": "a752a89a07b5b90ecbe6ccaf44358492aa8da6c562d608c8880d24d77088af7e",
    "verdify_ingestor_runtime_login": "b17c9da67fe6456c1fd470ac5dc82dfdd20320b3d808c482162b11952bd57011",
}
SUCCESSOR_289_MCP_DIGEST = SUCCESSOR_288_MCP_DIGEST
# Exact290 (#1358): time in band graded against the band the controller served. The table, the
# functions and the scorecard view are verdify's; the one EXECUTE goes to the matview-refresh duty in
# its own schema, so no runtime seal moves and no receipt is re-sealed. The rolled-back native
# qualification measures them.
SUCCESSOR_290 = "290-band-compliance.sql"
SUCCESSOR_290_SHA256 = "557d8d03a61a284e05e1b9bc26db7e3748898531ea7b80f0a6b4e458c922e6be"
SUCCESSOR_290_DIGESTS = SUCCESSOR_289_DIGESTS
SUCCESSOR_290_MCP_DIGEST = SUCCESSOR_289_MCP_DIGEST
# Exact291 (#1362): v_energy_daily integrates |ch0| + |ch1| and gains signed_kwh and
# sign_corrected_samples; daily_summary energy is refreshed from 2026-09-27. The view's relation entry
# (text and columns) is in both ordinary digests, so the api and ingestor seals move and both receipts
# are re-sealed; no MCP role or PUBLIC holds an entry on the view, so the MCP seal stays 290's. 291
# chains from 290; the rolled-back native qualification (290 applied first) measures them.
SUCCESSOR_291 = "291-energy-daily-load-magnitude.sql"
SUCCESSOR_291_SHA256 = "afd21ce741451d2530f78e94fb82bf1f7a3159476350cd6eb527a1543ae664ae"
SUCCESSOR_291_DIGESTS = {
    "verdify_api_runtime_login": "b4b8499b426ef1c7abb2c6c996dee098d9aec968ddc3292d210cca70c2e77b76",
    "verdify_ingestor_runtime_login": "2dcc7c99cd7cb2e80745ee1f2f05af9f5fa3dcdf0f6bbdd34e9cf1b870692806",
}
SUCCESSOR_291_MCP_DIGEST = SUCCESSOR_290_MCP_DIGEST
# Exact293 (#1327, #1328): plantings on the location tree. Layout columns, shelf_water_lines, crop_occupancy,
# the end_reason/source/actor columns and the dashboard, MCP and ingestor grants move all three seals. 293
# chains from 291 (292 is a gap); the rolled-back native qualification on production at 291 measured them.
SUCCESSOR_293 = "293-crop-plantings.sql"
SUCCESSOR_293_SHA256 = "fe591976baeb81eb7676b6ff3198a9f370ba6bb7db8f69218c1d5f47ddbd48b7"
SUCCESSOR_293_DIGESTS = {
    "verdify_api_runtime_login": "f0a0d02a96692609b37d8429085163f4ce2668431a1840f7b1635856d846a547",
    "verdify_ingestor_runtime_login": "533b81f25b05bb544d4ecffe62d4c16c51644acff1190bbde2a85dc49130687e",
}
SUCCESSOR_293_MCP_DIGEST = "2f5f7ccadf8006a351353c4fce8aec9a59f634b605adf2bcda5e6e61dbe254b9"
# Exact294 (#1350, #1366): planner_pack, the planner_inference_runs attempt columns, the retained
# weather_forecast archive and its daily job, the planner duty's views and owner-run functions, and the
# heater notes. Nothing carries an api, ingestor, MCP or PUBLIC privilege, so every seal keeps 293's value
# and no receipt is re-sealed. Chained from 293; 294 and 296 ship in one PR, in that order.
SUCCESSOR_294 = "294-cortex-planner-shadow-storage.sql"
SUCCESSOR_294_SHA256 = "99e1feb22a465bafb7adf5852fec5def47357a5b9cd6bd15314c93c02697bb5d"
SUCCESSOR_294_DIGESTS = SUCCESSOR_293_DIGESTS
SUCCESSOR_294_MCP_DIGEST = SUCCESSOR_293_MCP_DIGEST
# Exact296 (#1351): knowledge_embeddings (halfvec 2560, Cortex embed.main) and its search function, SELECT and
# EXECUTE for the MCP duty only. That moves the MCP seal and re-seals its receipt; neither object carries an
# api or ingestor entry, so both ordinary seals stay 294's. Chained from 294. The rolled-back native
# qualification (production at 291, 293 and 294 applied first) measured the MCP seal; its fixture records it.
SUCCESSOR_296 = "296-knowledge-embeddings-cortex.sql"
SUCCESSOR_296_SHA256 = "aec163e31534e28d7ffd2e5b4bc0402819c8096c70d1d5ab28a804dec795d40d"
SUCCESSOR_296_DIGESTS = SUCCESSOR_294_DIGESTS
SUCCESSOR_296_MCP_DIGEST = "984604e2c5e99ec801a752792373b53b1e817e5667b10ae35798da5c88eb0ef9"
# Exact301 (#1346): greenhouse_brief, the snapshot on Now. The dashboard duty writes it and the MCP duty reads
# it; neither ordinary login reaches it, so the api and ingestor seals keep 296's values, and the MCP SELECT moves
# the MCP seal, whose receipt is re-sealed. Chained from 296 (#1388); the rolled-back native qualification
# (production at 291, 293, 294 and 296 applied first) measured the MCP seal.
# First migration that drops the observed-minute column the 249 grant names (#1623).
OBSERVED_MINUTE_COLUMN_DROP_SEQ = 309
SUCCESSOR_301 = "301-greenhouse-brief.sql"
SUCCESSOR_301_SHA256 = "24945842499e5d907d2c49ef4cbf4e57ada2f29b297c9744edd055421f7d0e1d"
SUCCESSOR_301_DIGESTS = SUCCESSOR_296_DIGESTS
SUCCESSOR_301_MCP_DIGEST = "af3f7ef2493b94b11e9e7c3f5ead6bf61c8542e477d26da117f3930b0530d873"
# Exact302 (#1361, #1360): four read views for the dashboard's Planner section, owned by verdify, with
# SELECT for the dashboard duty only, so no runtime seal moves and no receipt is re-sealed. It follows 301 in
# the same change; the rolled-back native qualification confirmed it.
SUCCESSOR_302 = "302-planner-section-reads.sql"
SUCCESSOR_302_SHA256 = "a18aeb0588b5f4e56b7a78ce3dea7c592873b9fae54f0701c45f6d9bbbd8f3bf"
SUCCESSOR_302_DIGESTS = SUCCESSOR_301_DIGESTS
SUCCESSOR_302_MCP_DIGEST = SUCCESSOR_301_MCP_DIGEST
# Exact303 (#1345): soil-moisture targets become configurable (the probe map, attribution columns, the order CHECK and
# the dashboard and MCP duties' SELECT and threshold UPDATE) and the backup slots lose the crop label. All three seals
# move: 217 protects soil_moisture_targets by name (api), the ingestor login reads it and the MCP duty gets its grants;
# every receipt is re-sealed. Chained from 302; the rolled-back native qualification measured the seals.
SUCCESSOR_303 = "303-soil-targets-configurable.sql"
SUCCESSOR_303_SHA256 = "fa983725905c01373290a490cd557fda86841a3c84cdee0f965513f924a3af97"
SUCCESSOR_303_DIGESTS = {
    "verdify_api_runtime_login": "42091d8bc52adfff17ef589ca7d71ac3a97fe37af4460b551a938f313635bb8c",
    "verdify_ingestor_runtime_login": "c7ad6a83e598b8f6da9ebd0086c008b13cfa2812647516ecdf8a7d1b32331940",
}
SUCCESSOR_303_MCP_DIGEST = "2c6a1cbe628ea66fafe30784189f6c9ba7c33983792a46cd7383d7dae67dc245"
# Exact304 (#1283): v_water_meter_daily ends each day at the next America/Denver midnight, so the 25-hour day
# cannot read complete with its last hour missing and the 23-hour day can read complete. The view keeps its columns,
# owner and ACL (the dashboard duty's SELECT only), so no runtime seal moves and no receipt is re-sealed.
# Chained from 303 (#1345).
SUCCESSOR_304 = "304-water-day-local-end.sql"
SUCCESSOR_304_SHA256 = "1d89d1807dcbb19905ad147f8c0596d6066df48733dd5103739e28529003d901"
SUCCESSOR_304_DIGESTS = SUCCESSOR_303_DIGESTS
SUCCESSOR_304_MCP_DIGEST = SUCCESSOR_303_MCP_DIGEST
# Exact305 (#1365): the nightly dry-out flag in daily_band_compliance (minutes at or above the dry-out floor
# between 00:00 and 06:00 local, and night_dried_out). The table keeps no ACL entry and the new function's
# PUBLIC EXECUTE is revoked, so no runtime seal moves. It follows 304 in the same change.
SUCCESSOR_305 = "305-band-nightly-dryout.sql"
SUCCESSOR_305_SHA256 = "4e2db419f15541080310ca99782f38f298b17d8318b845a997b88672799b971e"
SUCCESSOR_305_DIGESTS = SUCCESSOR_304_DIGESTS
SUCCESSOR_305_MCP_DIGEST = SUCCESSOR_304_MCP_DIGEST
# Exact306 (#1433): the SQL mirror of verdify_schemas.vpd_envelope (the achievable night VPD envelope), nine pure
# functions that are verdify's with PUBLIC's EXECUTE revoked, so no runtime seal moves. It follows 305.
SUCCESSOR_306 = "306-vpd-envelope-sql-mirror.sql"
SUCCESSOR_306_SHA256 = "6d87f428b317cac9b4179f191d8342d897c29bd2b3046d6e61bb41e11bc41094"
SUCCESSOR_306_DIGESTS = SUCCESSOR_305_DIGESTS
SUCCESSOR_306_MCP_DIGEST = SUCCESSOR_305_MCP_DIGEST
# Exact307 (#1184, ingest slice): climate.ppfd_umol_m2_s for the canopy PAR meter, appended to the runtime write
# facade v_runtime_climate_write with INSERT for the ingestor duty. The api, ingestor and MCP duties read climate
# through table-level SELECT; the rolled-back native qualification measures the successor seals. It follows 306.
SUCCESSOR_307 = "307-climate-ppfd-column.sql"
SUCCESSOR_307_SHA256 = "8f6b6c9baaa5652d89bf6a48b3cd503df1c14d360181e0f1bfdbe0e53349d544"
SUCCESSOR_307_DIGESTS = {
    "verdify_api_runtime_login": "021da321ca9bfa77f5f5724a3e3d8f2e7463b4a1435e47f8b3aa81e4fb8f22ac",
    "verdify_ingestor_runtime_login": "95ba4bed31a9598ddbd1f2d269d1345d205496f3dcfc784b55d9905ab3128a1e",
}
SUCCESSOR_307_MCP_DIGEST = "2c6a1cbe628ea66fafe30784189f6c9ba7c33983792a46cd7383d7dae67dc245"
# Exact308 (#1184, DLI slice): v_dli_current and v_dli_daily integrate canopy PPFD, the validity ledger opens
# dli-validity-v2-par in place of 195's fail-closed CHECK, and the dashboard duty reads both views. The ledger is a
# protected relation of the ordinary boundary; the rolled-back native qualification measures the successor seals. It
# follows 307.
SUCCESSOR_308 = "308-dli-canopy-ppfd.sql"
SUCCESSOR_308_SHA256 = "564c6df281c836a19a4632caf6ed001832bbd1d5da5749b8a5d607a1bb4a752d"
SUCCESSOR_308_DIGESTS = {
    "verdify_api_runtime_login": "abe5012d9c2c9a4d02049b7ab585ff883e3e855d8065fadb18f59ade662307e0",
    "verdify_ingestor_runtime_login": "0d7c46acb4cd65df380602c94ff0efc9acf2dea64768c4b7dea12ed7cdf3ef2f",
}
SUCCESSOR_308_MCP_DIGEST = "5d3e5448a5f35ba198ef830fef8946df92ecbbca921e7b20a84d30ba7cbb7d49"
# Exact309 (one band, #1623): planner_score is the served-band compliance, planning water excludes house water,
# modelled energy reports without zero-width coefficient bounds; the crop-band grading, the inference-infra telemetry
# (two protected runtime write facades) and 25 never-written daily_summary columns retire, and the ordinary digest
# drops them from its closure lists. The rolled-back native qualification measured the successor seals. It follows
# 308.
SUCCESSOR_309 = "309-one-band-retirement.sql"
SUCCESSOR_309_SHA256 = "65c356059893386dd49aa2531555875f287272e33f48aba46c6d082cfd25b0d1"
SUCCESSOR_309_DIGESTS = {
    "verdify_api_runtime_login": "f4fa14a4bb8a9430922a717194b328e8104b8a7c34be2f25f9c556372e43667e",
    "verdify_ingestor_runtime_login": "41ad8abfea5bbfb587b882e69e08af3832dd33b9b1a1d536b3b48a95aadff443",
}
SUCCESSOR_309_MCP_DIGEST = "16ece5c6457f67f7865da99a3534452d9d8c2b9f0bb35e58ff664030a489ad22"
# Exact310 (#1668, plan section 10): the daily record of relay starts and run time with lost OFF events repaired,
# metered kWh, furnace therms, metered gallons and drying time (daily_relay_record, daily_record, v_daily_record),
# refreshed by the matview-refresh duty. The relations keep no ACL entry and every new function's PUBLIC EXECUTE is
# revoked, so no runtime seal moves and no receipt is re-sealed. It follows 309.
SUCCESSOR_310 = "310-daily-record.sql"
SUCCESSOR_310_SHA256 = "2f0aa50d6ff2401cc08e734214ca73fdac0ea279a495b1846f2b37fdabe3acd1"
SUCCESSOR_310_DIGESTS = SUCCESSOR_309_DIGESTS
SUCCESSOR_310_MCP_DIGEST = SUCCESSOR_309_MCP_DIGEST
# Exact311 (#1667, plan section 9): one compliance definition. It stores August from the first day the band audit
# rows still cover, adds the capacity-limited minutes to daily_band_compliance and appends them and the night
# dry-out minutes to v_daily_scorecard. The table keeps no ACL entry, the scorecard keeps its dashboard grant and
# the new function's PUBLIC EXECUTE is revoked, so no runtime seal moves. It follows 310.
SUCCESSOR_311 = "311-one-compliance-definition.sql"
SUCCESSOR_311_SHA256 = "b53904cde320fc4a2543017c4d5733bc31528fd4a4c57e8c68e940b394c935f7"
SUCCESSOR_311_DIGESTS = SUCCESSOR_310_DIGESTS
SUCCESSOR_311_MCP_DIGEST = SUCCESSOR_310_MCP_DIGEST
# Exact312 (#1633, package 6): the operator API's product metrics read daily_band_compliance and daily_record
# (SELECT to the dashboard duty) and the power meter through v_dashboard_energy (SELECT to the dashboard duty alone).
# energy's own ACL is unchanged and no relation gains an api, ingestor, MCP or PUBLIC entry, so no runtime seal
# moves. It follows 311.
SUCCESSOR_312 = "312-operator-metrics-reads.sql"
SUCCESSOR_312_SHA256 = "66e6bfe12302b2d2756514a2c9903f05e728b1326d6c21aee07362baeca7afa2"
SUCCESSOR_312_DIGESTS = SUCCESSOR_311_DIGESTS
SUCCESSOR_312_MCP_DIGEST = SUCCESSOR_311_MCP_DIGEST
# Exact313 (#1659, climate refactor 5.1): the daily review's own table, planner_review, with the ingestor and MCP
# duties' grants on it and the ingestor's on v_daily_record. All three seals move and all three receipts are
# re-sealed with the rolled-back production probe's literals. It follows 312.
SUCCESSOR_313 = "313-planner-review.sql"
SUCCESSOR_313_SHA256 = "933d856e07503d36115b744eea09b4208e688ad2bbec06f48692e2a850d58e0b"
SUCCESSOR_313_DIGESTS = {
    "verdify_api_runtime_login": "4a39a38fcb5cebc8aa5385b8569db3969fece16210e5c505188624c1b84f6820",
    "verdify_ingestor_runtime_login": "ca2eea00fdfbbef0ddc34a8d29471d5ffc98c299e17b0772f9ee583fdb5e831f",
}
SUCCESSOR_313_MCP_DIGEST = "5b31cf1e74b78963e266cfd22dc3867a7972dbb53eff209f3c121781fb90f8dc"
# Exact314 (#1633, host release 3): nine nullable diagnostics columns for the controller's own health on the
# ingestor's write facade, and gap_replay_quarters, the ledger of replayed gap-log quarters. The ingestor duty's
# grants move its seal; the api and MCP seals are measured again. Measured by the native probe of 2026-11-16: the
# api and ingestor seals move, the MCP seal is 313's. It follows 313.
SUCCESSOR_314 = "314-controller-health-and-gap-ledger.sql"
SUCCESSOR_314_SHA256 = "568e0f739d735693c019c7e0bd673820ca5a1eff318e57cc23e6d409c5be680f"
SUCCESSOR_314_DIGESTS = {
    "verdify_api_runtime_login": "e46edc0830022a67995caf59825649963e27557256b4e0e23e6fb423eee2f373",
    "verdify_ingestor_runtime_login": "86372bad7c5108b4e461579c10d46f4977a82ea26ea218dd07361680adfd365c",
}
SUCCESSOR_314_MCP_DIGEST = "5b31cf1e74b78963e266cfd22dc3867a7972dbb53eff209f3c121781fb90f8dc"
# Exact315 (#1633, host release 4; RULINGS AF7, AF9, AF10): v_data_trust_ledger and v_irrigation_day_coverage read
# 314's replay-aware gaps, the relay counter reconciliation view for the dashboard and ingestor duties, and three nullable
# diagnostics health columns on the ingestor's write facade. The ingestor duty's grants move its seal; the api and MCP
# seals are measured again. Measured by the native probe of 2026-11-16: all three move (the MCP duty reads
# v_irrigation_day_coverage). It follows 314.
SUCCESSOR_315 = "315-replayed-gaps-counter-check-and-health.sql"
SUCCESSOR_315_SHA256 = "a5cadbc8645f7ee3fde65c41e8709b6dba6295dce1fa4f3406237f081dd49fff"
SUCCESSOR_315_DIGESTS = {
    "verdify_api_runtime_login": "7022e3a448569e051a81a19ff621bade902fab0b393c2e45756f7bb9449702dc",
    "verdify_ingestor_runtime_login": "3ead905daede269bd598b38c86c0477d33e1b51c425a2efc7d5c16c042a745f2",
}
SUCCESSOR_315_MCP_DIGEST = "ae8180a5fc5dc400fc0f9c49fc6f069c89af033a9b9425ef52a14bf85b202256"
# Exact316 (#1633, host release 4; contracts phase4-drops): the first drops of the climate refactor, the experiment
# v2, the policy twin, the planner graph, memory and pack tables, forecast_deviation_thresholds, the retired planner
# experiment views and thirteen retired roles, each table archived first. The dropped grants move the seals, measured
# by the native probe of 2026-11-16: all three move. It follows 315.
SUCCESSOR_316 = "316-experiment-v2-and-shadow-drops.sql"
SUCCESSOR_316_SHA256 = "8439a0e4d9c6cc2809a4a6f61b1a217e2e6ffba1320cad2f55c9582baf56924c"
SUCCESSOR_316_DIGESTS = {
    "verdify_api_runtime_login": "46285cc61b12abcb6e08a3898941a837f0c9c8701761408d8af901e30a291d76",
    "verdify_ingestor_runtime_login": "74023040d4e1cec522dc7cc0b51348c0898e7006da193b4a3b96613eac49ad4f",
}
SUCCESSOR_316_MCP_DIGEST = "d78c9a7e114bdece47f0a9f6768e3c3d869a1598dcfce38b1a668ef631551929"
# Exact317 (#1633, host release 5; #1734): the band readers read the served band (fn_band_timeline, the climate action
# scorecard and effectiveness, v_greenhouse_state, v_heating_staging, fn_heat_staging_inversion), v_setpoint_forward
# goes, the retired irrigation readback counts read NULL, the relay counter check gains boots and the early-record
# rule, and daily_relay_record's run columns are defined. The seals are measured by the native probe; until then the
# literals are 316's (fail closed). It follows 316.
SUCCESSOR_317 = "317-served-band-readers-and-relay-record.sql"
SUCCESSOR_317_SHA256 = "83aed4a2c57f9a70225b70ecaa44bdc89ca9f8fe5e4bfac9b41da70c1880eed4"
SUCCESSOR_317_DIGESTS = {
    "verdify_api_runtime_login": "956b9db1d8755c0c008dc16c5b4c287af021f19e63d9481ec42af14aca28d87d",
    "verdify_ingestor_runtime_login": "d388eb9b34e866b8f33e25040cf0e0ae7a829f97cff7e13ae158a6b0613bca5d",
}
SUCCESSOR_317_MCP_DIGEST = "aa26302d0e3a0931a5f91ce9f23c660a5a240cb59de1a4d5605f38638b534718"
# Exact318 (#1633, host release 5; #1734, review C-9): the 27 planner lessons that teach the retired plan cycle are set
# inactive. Data only, so its seals are 317's. It follows 317.
SUCCESSOR_318 = "318-retire-plan-cycle-lessons.sql"
SUCCESSOR_318_SHA256 = "58910b66c5f9bcc2b771d7b3ae43e084e122e990095bd083f60647860f9368b3"
SUCCESSOR_318_DIGESTS = SUCCESSOR_317_DIGESTS
SUCCESSOR_318_MCP_DIGEST = SUCCESSOR_317_MCP_DIGEST
# Exact319 (#1770, host release 6; #1633, #1734): v_band_device_divergence's mode reads the newest diagnostics row that
# carries a band_source. The view is in a runtime's readable set, so the seals are measured by the native probe.
# It follows 318.
SUCCESSOR_319 = "319-band-divergence-mode-ignores-partial-rows.sql"
SUCCESSOR_319_SHA256 = "6ea156b44640b7ceb3255126584a57676e1fd7139f35358a3f17e8412d3e9f77"
SUCCESSOR_319_DIGESTS = {
    "verdify_api_runtime_login": "b227cdf249d50b28bd110be2e994aa58ef27b546dc508b56b912093d790e70fd",
    "verdify_ingestor_runtime_login": "12d74c04e3f189f324dba042cfe0948bd794be63f64b84dc12e0dcdc8a51828c",
}
SUCCESSOR_319_MCP_DIGEST = "aa26302d0e3a0931a5f91ce9f23c660a5a240cb59de1a4d5605f38638b534718"
# Exact320 (dashboard read model): the operator API reads planner_review, daily_relay_record and gap_replay_quarters
# through v_dashboard_review, v_dashboard_relay_day and v_dashboard_gap_replay, column projections owned by verdify
# with SELECT to the dashboard duty alone. The tables' own ACLs are unchanged and no relation gains an api, ingestor,
# MCP or PUBLIC entry, so no runtime seal moves. It follows 319.
SUCCESSOR_320 = "320-dashboard-projections.sql"
SUCCESSOR_320_SHA256 = "71deafa19652c44c110e8f7370db4cb5bbfa359853301dd69a680bb26cbcbfc1"
SUCCESSOR_320_DIGESTS = SUCCESSOR_319_DIGESTS
SUCCESSOR_320_MCP_DIGEST = SUCCESSOR_319_MCP_DIGEST
# Exact321 (iso-2 F2 and F4, #1668 items 2 and 3; #1633, #1734): the ingestor runtime may mark replayed gaps and read
# v_data_gaps_unreplayed and daily_band_compliance; a water counter reset keeps the gallons used since boot, a flap
# delta is held out of the totals and an all-wetting overlap is scoped climate_wetting. The grants widen the ingestor
# boundary, so the seals are measured by the native probe. It follows 320.
SUCCESSOR_321 = "321-ingestor-gap-and-compliance-reads-water-reset-delta.sql"
SUCCESSOR_321_SHA256 = "614190ef3f32c728d8ca667e854d0559c36573ab204c9ef03851d57395787a5c"
SUCCESSOR_321_DIGESTS = {
    "verdify_api_runtime_login": "6c25f8edeca86917bc4b0c8bb7aa960d6d6a280bfaf2e32b574701439d52f40c",
    "verdify_ingestor_runtime_login": "b37744a7416c1a79835f5876fd3357b1e18c1f3ca91b721005c740c1b6debf42",
}
SUCCESSOR_321_MCP_DIGEST = "aa26302d0e3a0931a5f91ce9f23c660a5a240cb59de1a4d5605f38638b534718"

SUCCESSOR_322 = "322-sen0604-wall-soil-telemetry.sql"
SUCCESSOR_322_SHA256 = "01763312b7a46a538698adcccd3667970a4d581e0fa7ade54023290589c94a97"
SUCCESSOR_322_DIGESTS = {
    "verdify_api_runtime_login": "100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e",
    "verdify_ingestor_runtime_login": "5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79",
}
SUCCESSOR_322_MCP_DIGEST = SUCCESSOR_321_MCP_DIGEST
# Exact323 (#1830): TimescaleDB 2.25.2 -> 2.29.2. The update is the file's first command (db/apply-migrations.sh
# runs it only when the migrate hook is armed for it, with a fresh verified backup); 2.29 drops the compressed
# hypertables and changes the chunk catalog the MCP digest reads, so the seals are measured by the armed, rolled-back
# native probe: the MCP seal moves, the API and ingestor seals do not.
# Once 323 is stamped the database is at 2.29.2 and never again at 2.25.2. It follows 322.
SUCCESSOR_323 = "323-timescaledb-2-29-2.sql"
SUCCESSOR_323_SHA256 = "37b54b7544b9527c677b226cd29ccd79fc1cd90be4afbb4099577cd9de6b227f"
SUCCESSOR_323_DIGESTS = {
    "verdify_api_runtime_login": "100231c37c0caf37be0bfde62454b223e17df91fbf0e8b0279f3c2e28ab23f0e",
    "verdify_ingestor_runtime_login": "5f507e44e0172534703829a626b47b7fff7576c0fbbc39d58516b986b8556a79",
}
SUCCESSOR_323_MCP_DIGEST = "be0b0a0924d3a583d0910db48702217d8f20ffd46fcb2b4637dace84e2515bf8"
# Exact324 (#1666): frozen climate rows are left out of the grade. fn_climate_frozen_rows is new and
# fn_band_compliance_5m is replaced, both verdify's with no grant beyond their owner; the days holding a frozen row
# are regraded. No relation or grant changes, so no runtime seal moves. It follows 323.
SUCCESSOR_324 = "324-frozen-climate-rows-not-graded.sql"
SUCCESSOR_324_SHA256 = "3349f9fe67b74e06581ba8b1f7625f9bd64ba264cdfb7daac1974a749b4da690"
SUCCESSOR_324_DIGESTS = SUCCESSOR_323_DIGESTS
SUCCESSOR_324_MCP_DIGEST = SUCCESSOR_323_MCP_DIGEST
# Exact325 (#1993): EXECUTE on the two TimescaleDB 2.29 bloom sparse-index functions for the four runtime roles that
# read setpoint_snapshot. The extension schema is outside the api and ingestor seals, which keep their values; the MCP
# seal hashes the MCP grants and moves to the value the rolled-back production qualification measured. It follows 324.
SUCCESSOR_325 = "325-bloom-sparse-index-readers.sql"
SUCCESSOR_325_SHA256 = "9123bca8353738e9f17516cded4dab19cea4550484a5e4f2806dee6cd2b2d7dd"
SUCCESSOR_325_DIGESTS = SUCCESSOR_324_DIGESTS
SUCCESSOR_325_MCP_DIGEST = "6ef24bdd4f8bf54b096c8d2604baab676398aabbdceb543903d7ea1bef5b4b1c"
# Exact326 (#1979): time in band per zone probe beside the house average (a new table and three functions, verdify's
# with no grant; the refresh replaced in place; v_daily_scorecard appends the probe shares). No seal moves. It follows
# 325.
SUCCESSOR_326 = "326-per-probe-band-compliance.sql"
SUCCESSOR_326_SHA256 = "8221f5ffbbbfc444e49f37a16c293e93648b2cd775a3141c48ea10436cf631ce"
SUCCESSOR_326_DIGESTS = SUCCESSOR_325_DIGESTS
SUCCESSOR_326_MCP_DIGEST = SUCCESSOR_325_MCP_DIGEST
# Exact327 (#1994, #2002): EXECUTE on the two bloom sparse-index functions for the four runtime roles that read a
# bloom-indexed hypertable through their own schema's facade (Grafana, HA backfill, the lab publisher, the planner), and
# Grafana's v_forecast_accuracy facade. No seal moves. It follows 326.
SUCCESSOR_327 = "327-compressed-chunk-readers-and-forecast-facade.sql"
SUCCESSOR_327_SHA256 = "a9b88c0f3cf2c2fef1eada713d54abf6304ca3c43c83b26d6d487c1edf3796f7"
SUCCESSOR_327_DIGESTS = SUCCESSOR_326_DIGESTS
SUCCESSOR_327_MCP_DIGEST = SUCCESSOR_326_MCP_DIGEST
# Exact328 (#1543): the two retired runtime logins (writer watchdog, HA backfill) lose their password verifiers and
# expire; they keep LOGIN for the bootstrap contracts. No seal moves. It follows 327.
SUCCESSOR_328 = "328-retired-runtime-logins-lose-their-credentials.sql"
SUCCESSOR_328_SHA256 = "393ac4cf92a9c566c5b4624ad3a427e2d8e9f046b5ccc0839724e7735a962e01"
SUCCESSOR_328_DIGESTS = SUCCESSOR_327_DIGESTS
SUCCESSOR_328_MCP_DIGEST = SUCCESSOR_327_MCP_DIGEST
# Exact329 (#2065): Grafana's v_water_attribution_daily facade reads public.v_water_attribution_daily directly instead
# of the 268 wrapper function, so a shared water panel computes only the columns it selects. No seal moves. It follows
# 328.
SUCCESSOR_329 = "329-grafana-water-attribution-facade.sql"
SUCCESSOR_329_SHA256 = "11982ccd5d1a096f321d151fbcd4273aee1c2a842be45328b70c6da9324e52d1"
SUCCESSOR_329_DIGESTS = SUCCESSOR_328_DIGESTS
SUCCESSOR_329_MCP_DIGEST = SUCCESSOR_328_MCP_DIGEST
# Exact330: climate and energy readings are kept for good; their two retention policies go. No seal moves. It follows
# 329.
SUCCESSOR_330 = "330-keep-climate-and-energy-readings.sql"
SUCCESSOR_330_SHA256 = "9b9c83954b493a9d6cdb6837c8ae99ca957dce8ab141315085723157d9e299db"
SUCCESSOR_330_DIGESTS = SUCCESSOR_329_DIGESTS
SUCCESSOR_330_MCP_DIGEST = SUCCESSOR_329_MCP_DIGEST
# Exact331: eight views in the lab publisher's own schema, for its role alone. No seal moves. It follows 330.
SUCCESSOR_331 = "331-lab-site-views.sql"
SUCCESSOR_331_SHA256 = "5edb3a86d1b62ffe60f9c5f8691256f8303dfb89866cc225100d10f4d5d34033"
SUCCESSOR_331_DIGESTS = SUCCESSOR_330_DIGESTS
SUCCESSOR_331_MCP_DIGEST = SUCCESSOR_330_MCP_DIGEST
# Exact334 (#2195): SELECT on crop_events for the ingestor's role, so the daily review reads the weekly plant checks. The
# api and ingestor seals hash every grant on a relation either login can reach, so both move. It follows 331.
SUCCESSOR_334 = "334-review-reads-weekly-checks.sql"
SUCCESSOR_334_SHA256 = "6ba2be8c9c1ad37364ca0bd31359497ec2ee1a75f2a6378f8ae7f2685f99af6f"
SUCCESSOR_334_DIGESTS = {
    "verdify_api_runtime_login": "60809f5f27b710d9c27ac006cbf0c8e5644c91cb281c2de0e70d979e6c040e5e",
    "verdify_ingestor_runtime_login": "5d131401145ba8ea0fb0eef02b21290c0f09646656df9ba26a73ee2e4bdba93c",
}
SUCCESSOR_334_MCP_DIGEST = SUCCESSOR_331_MCP_DIGEST
# Exact335 (#2118, #2200, #2201, #2202): a step after a gap and the gallon after a close are booked, power readings whose
# clock leads by up to two seconds count, and the stored days follow. The api and ingestor seals hash the water
# materializer, the api's also the health view and the ingestor's the energy view, so both move. It follows 334.
SUCCESSOR_335 = "335-water-and-power-counted-right.sql"
SUCCESSOR_335_SHA256 = "22f5fde1a21ffea1765afcad19c1f3fd67826f6d2a2bc26d0905fabdeea10d6d"
SUCCESSOR_335_DIGESTS = {
    "verdify_api_runtime_login": "7b7964bb180472a11a5bd5a053d416ead89993ac63d6483739a35ae87df82c9d",
    "verdify_ingestor_runtime_login": "333d0d3d36c6df132b57f0aa87f660a6d70ef552f42de4eaa48eab77691faf74",
}
SUCCESSOR_335_MCP_DIGEST = SUCCESSOR_334_MCP_DIGEST
# Exact336 (#2118, #2203, #2187, #2279): retired parts leave. fn_runtime_ordinary_boundary_digest names three relations
# fewer and the MCP role loses its grant on the alert runbook table, so all three seals move. It follows 335.
SUCCESSOR_336 = "336-retired-parts.sql"
SUCCESSOR_336_SHA256 = "2fdaa7a2ded1d85ef28b1fa71d3da7efc3d2e60d89ae6a27f5c04885291100c4"
SUCCESSOR_336_DIGESTS = {
    "verdify_api_runtime_login": "a949149ec3ba951586f0d8ab63ff4dcb7b302d264304b0a99dc85d4d15fb63d8",
    "verdify_ingestor_runtime_login": "5858089540bd2ca2723e93ccc820e47e5fe84c3e2ae2147c36631e417c5bc7fb",
}
SUCCESSOR_336_MCP_DIGEST = "56515c541a85e36ad4f7c2c2fbec9e19c97cf42ec2262c905db6c9319e7ee56b"
# Exact337: three database logins that no seal reads. The metrics exporter gets one of its own, and two are switched off.
# No seal moves. It follows 336.
SUCCESSOR_337 = "337-database-logins.sql"
SUCCESSOR_337_SHA256 = "129a888bb45f4b524999f3e52069a00e2bfdff03b269f6094152188ed5411bd2"
SUCCESSOR_337_DIGESTS = SUCCESSOR_336_DIGESTS
SUCCESSOR_337_MCP_DIGEST = SUCCESSOR_336_MCP_DIGEST
# Exact338 (#2210): the API's role keeps the rights of the routes that are left and loses every other grant, so the api
# and ingestor seals move. It follows 337.
SUCCESSOR_338 = "338-api-login-loses-unused-rights.sql"
SUCCESSOR_338_SHA256 = "3065cea12d713fdc1fa96a94a75357a8216ba80d04480f7ef7156270b65c993b"
SUCCESSOR_338_DIGESTS = {
    "verdify_api_runtime_login": "a4cf2c7721c544a6d1287e5e91e759c86aa229a1850db0475302c0c657368477",
    "verdify_ingestor_runtime_login": "8938ac1accf4d2d85f58621383f009c8fa63524f9daa406a0f3b1e2e91686950",
}
SUCCESSOR_338_MCP_DIGEST = SUCCESSOR_337_MCP_DIGEST
# Exact339 (#2118, #2235): the lighting reads take only the rows that decide, the health score reads the newest row that
# has each figure, and the dashboard may read how far the water ledger is booked. The ordinary seals hash all of these,
# so both move. It follows 338.
SUCCESSOR_339 = "339-fast-reads.sql"
SUCCESSOR_339_SHA256 = "4e30cfff3fa9d19940ff9237f2575ed55332a4db77d7693a5154a8cb35f8a56f"
SUCCESSOR_339_DIGESTS = {
    "verdify_api_runtime_login": "6ddf3076f9456c589146182f9ae8330ed5919f6e9f07afc77af2660a2e238224",
    "verdify_ingestor_runtime_login": "003a4929580edfa816abd945c1d1ed4c122c9b63cbdeb2679eadf24b40dc4bba",
}
SUCCESSOR_339_MCP_DIGEST = SUCCESSOR_338_MCP_DIGEST
# Exact340 (#2197, #2118, #2235): the registry marks a sensor that is not trusted, and Grafana reads the watering
# programs. No role behind a seal may read either, so no seal moves. It follows 339.
SUCCESSOR_340 = "340-true-charts.sql"
SUCCESSOR_340_SHA256 = "600e1ced1eab7c49ad4c3d963eca81f2aa43f27f189e385581e6b29549c5863d"
SUCCESSOR_340_DIGESTS = SUCCESSOR_339_DIGESTS
SUCCESSOR_340_MCP_DIGEST = SUCCESSOR_339_MCP_DIGEST
# Exact341 (#2230): views, functions and tables that nothing reads leave, and the digest function names less. All three
# seals move. It follows 340.
SUCCESSOR_341 = "341-objects-without-a-reader.sql"
SUCCESSOR_341_SHA256 = "208b2f2df4d2ff7b01c2dcda123da0b55a78520a290989729c85558d234fb034"
SUCCESSOR_341_DIGESTS = {
    "verdify_api_runtime_login": "c6ad369043e9ee987699bb310fff6ecad8bcb001d57d4a638b6c15e3a7233559",
    "verdify_ingestor_runtime_login": "2bbf769b8f88ae1f2f301f9935eff5c1274195334b9d6c3b04e128893f9ec7af",
}
SUCCESSOR_341_MCP_DIGEST = "4eeff30a5cb4effa304b8723dad5ff0c8cf4a459d4dcc55e73c2b16ce00445c6"
# Exact342 (#2204): the ingestor's four ledgers keep 35 days, and the owner can read which queries are slow. No login
# may read either, so no seal moves. It follows 341.
SUCCESSOR_342 = "342-short-ledgers.sql"
SUCCESSOR_342_SHA256 = "9bcaa06e24fca7a6117fda9c91ee637a79e913ef56b1ceaf05356aa269f7b5e3"
SUCCESSOR_342_DIGESTS = SUCCESSOR_341_DIGESTS
SUCCESSOR_342_MCP_DIGEST = SUCCESSOR_341_MCP_DIGEST
# Exact343 (#2390): TimescaleDB 2.29.2 -> 2.29.3 as the file's first command, on PostgreSQL 16.16, with pgvector 0.8.7
# and two rebuilt indexes. The MCP seal hashes two functions of TimescaleDB, whose definitions name the library with its
# version, so it moves. The ordinary seals leave extensions out. It follows 342.
SUCCESSOR_343 = "343-timescaledb-2-29-3.sql"
SUCCESSOR_343_SHA256 = "9dd9225297da83ec7faf86b9c8233e8b99075958c6f0f9c0a73fff9201922610"
SUCCESSOR_343_DIGESTS = SUCCESSOR_342_DIGESTS
SUCCESSOR_343_MCP_DIGEST = "dffb7895716cf0f71b5fd6aba38558e6534299ecb83e0e5a9f30e1f1bb5f4d07"
# Exact344 (#2410, #2193): the ingestor's role may read the stored run times, the trust marks of the sensors and the
# water of each watering. The ordinary seals hash these grants. It follows 343.
SUCCESSOR_344 = "344-stored-run-times.sql"
SUCCESSOR_344_SHA256 = "f91f59d67e9dab22425a63fc3cad34c73a41672b9ed40374746cd83f7502147b"
SUCCESSOR_344_DIGESTS = {
    "verdify_api_runtime_login": "50a157c7f0155b13f58ddf7ed01db89905f964ea432c330b74db8c491ceede28",
    "verdify_ingestor_runtime_login": "1bf791ca5b88a3040943f6c4391492d592bad2d3075c2e5ed259bfd136b7e326",
}
SUCCESSOR_344_MCP_DIGEST = SUCCESSOR_343_MCP_DIGEST
# Exact345 (#2370): the greenhouse row loses the two columns of the controller connection. It follows 344.
SUCCESSOR_345 = "345-controller-address-leaves-the-table.sql"
SUCCESSOR_345_SHA256 = "a1c5db9c46f476c5e327b1ab3b9543d52adef0204d78875bdea56a5c0aeae9cc"
SUCCESSOR_345_DIGESTS = {
    "verdify_api_runtime_login": "6dcd6e15bf55213b0ef235a35d0e5befda4a3dea655755b6e7b94bdf06fbd94e",
    "verdify_ingestor_runtime_login": "ea815a289022cd1afeb35734d034b5d676ade53822989f6cc2cc844c2323de6b",
}
SUCCESSOR_345_MCP_DIGEST = "dffb7895716cf0f71b5fd6aba38558e6534299ecb83e0e5a9f30e1f1bb5f4d07"
# Exact346 (#2370, #2365): what no program writes or reads leaves the database, with the extension vector. The digest of
# the ordinary logins itself loses the names that go, so every seal moves. It follows 345.
SUCCESSOR_346 = "346-tables-without-a-writer.sql"
SUCCESSOR_346_SHA256 = "d0d8fb2800cbdbeab3c10d256edd1ad8441dbe335ce56913ec5ceccdafecbfc2"
SUCCESSOR_346_DIGESTS = {
    "verdify_api_runtime_login": "4682d3c28f6e3125da991d65587c18f84b307cb01697840232d92ac1355ee3d9",
    "verdify_ingestor_runtime_login": "f8e958246de3524f072c2dcc0983af15d37f60aa356aa04bdf1a9670bbfbd7e2",
}
SUCCESSOR_346_MCP_DIGEST = "215c095495670ae7cdd17e95ad49c8ecc8a0e821f416073f92aa9882fe57a70f"
# Exact347: the nightly dump and the daily base backup get logins of their own. No seal reads them. It follows 346.
SUCCESSOR_347 = "347-backup-logins.sql"
SUCCESSOR_347_SHA256 = "27d9a9e372038f9f067ae82bb46fe9e095d0b02a92e70ffac56567343828f3c5"
SUCCESSOR_347_DIGESTS = SUCCESSOR_346_DIGESTS
SUCCESSOR_347_MCP_DIGEST = SUCCESSOR_346_MCP_DIGEST
# Exact348 (#2410): two views read only the days that they need. The seals contain the text of the views. It follows 347.
SUCCESSOR_348 = "348-equipment-runtime-reads-its-days.sql"
SUCCESSOR_348_SHA256 = "ef1659a8cae3d658243eea86056f11370ed61b8bdd8856bf20c8a2bd2d72f10b"
SUCCESSOR_348_DIGESTS = {
    "verdify_api_runtime_login": "e835063ad389cfc341b425551b750edd73cdc316721362029164421f49030536",
    "verdify_ingestor_runtime_login": "8b59df4bf583085c7e957ed8ba7f7b9cee9a6c2f200455454ba2b5acd8725db3",
}
SUCCESSOR_348_MCP_DIGEST = "bda175c2ddd2c533b004566c4cec4686458090a341701ba1431997779d45b080"
# Exact349 (#2118): four unused roles go, and the api loses one right. The ordinary seals move, MCP's stays. It
# follows 348.
SUCCESSOR_349 = "349-unused-logins-leave.sql"
SUCCESSOR_349_SHA256 = "3a1c3b948fa2b116b9aae39a03a92a5000fbe0e6361c8b0df60c161c08757d25"
SUCCESSOR_349_DIGESTS = {
    "verdify_api_runtime_login": "12f3e666382beb976844849f07a504915479ac7c5ab5bfb9d3a08ab69ea522c2",
    "verdify_ingestor_runtime_login": "a9fdf8ad79406705a8caec23d6f8e2a2eae49f2cb3aa4aaab58fb58938e0d20b",
}
SUCCESSOR_349_MCP_DIGEST = SUCCESSOR_348_MCP_DIGEST
SUCCESSOR_350 = "350-chart-data-projections.sql"
SUCCESSOR_350_SHA256 = "82e34fce326298c8e77c0035800f417b2adcb7673e2567ca6e49c389f96b115e"
SUCCESSOR_350_DIGESTS = SUCCESSOR_349_DIGESTS
SUCCESSOR_350_MCP_DIGEST = SUCCESSOR_349_MCP_DIGEST
SUCCESSOR_351 = "351-chart-function-grants.sql"
SUCCESSOR_351_SHA256 = "819314be5da218f5851affb9663358af9e417dce65c479fc5e434f02e0a9a000"
SUCCESSOR_351_DIGESTS = {
    "verdify_api_runtime_login": "88bcdc7576d983eac531029deea2cddfedfc84795ceb3f583c798b20eba6bb4b",
    "verdify_ingestor_runtime_login": "90d5b484a9f2ff8e9eb852ecaf9ec0693db225773ae38676216b8db0240e1796",
}
SUCCESSOR_351_MCP_DIGEST = "31aff60922f4c69ce32b4bad5fae39873c0e52f4a0ed114210a9bed80759179b"
SUCCESSOR_352 = "352-chart-state-projections.sql"
SUCCESSOR_352_SHA256 = "c9a15f9a841f9bfdd19b7c786c38e29360364453436ff5392f0610efdc93484c"
SUCCESSOR_352_DIGESTS = SUCCESSOR_351_DIGESTS
SUCCESSOR_352_MCP_DIGEST = SUCCESSOR_351_MCP_DIGEST
SUCCESSOR_353 = "353-bounded-chart-views.sql"
SUCCESSOR_353_SHA256 = "3a58b4ef6e69545c4c354d0bc39b39aa6e43b5af0e494516131733b9c3f23699"
SUCCESSOR_353_DIGESTS = {
    "verdify_api_runtime_login": "8550c7edb5f502b58d24e0426cea12f49a2acffd66b72d2b5d59223c39399c9e",
    "verdify_ingestor_runtime_login": "8e8b5dccc3ce99da8a36f3dd5fd351c2b5b57d1d74ca5c940f25faeac805a254",
}
SUCCESSOR_353_MCP_DIGEST = SUCCESSOR_352_MCP_DIGEST
SUCCESSOR_354 = "354-disease-risk-hours.sql"
SUCCESSOR_354_SHA256 = "f4c4396ece2d64d3791ff75d7cb71e22a1fe585cdbf138b10c01388b888f0d7f"
SUCCESSOR_354_DIGESTS = SUCCESSOR_353_DIGESTS
SUCCESSOR_354_MCP_DIGEST = SUCCESSOR_353_MCP_DIGEST
SUCCESSOR_355 = "355-equipment-health-freshness.sql"
SUCCESSOR_355_SHA256 = "1cf40501125278290099e22401606a9ae17dad6a74cf5491a8b0e124ae21afab"
SUCCESSOR_355_DIGESTS = {
    "verdify_api_runtime_login": "59bc31c6383ac1ab5c2010aca3c9fda3ff77c800065ace299777aa7d44a44daf",
    "verdify_ingestor_runtime_login": "6eeabfc13f934473e93a0a6eb7c1dbd92f8323f05feceebf0b1ce64fdb9a19aa",
}
SUCCESSOR_355_MCP_DIGEST = SUCCESSOR_354_MCP_DIGEST
SUCCESSOR_356 = "356-coarser-site-constants.sql"
SUCCESSOR_356_SHA256 = "ae373847e1db5770d02928f9810ec496d45f373df2be6c623a56a891a8c832d4"
SUCCESSOR_356_DIGESTS = {
    "verdify_api_runtime_login": "8a2f3f4ab83c324d4be35cf6e60befa42dada07b9f6777f43a6f6ba26cc6e875",
    "verdify_ingestor_runtime_login": "879dc120fffdc4824752b234f1a3405c18cbc31bd57ddb3827a835010778a7b7",
}
SUCCESSOR_356_MCP_DIGEST = "8598f66bb307097177d220d603015078e798cbe28e43fa6a93f95c5a83383d72"
SUCCESSOR_357 = "357-mcp-band-read-only.sql"
SUCCESSOR_357_SHA256 = "9f8d92827496209183782757ef4f88a10be5e6e5dad69fb3b52a90e97d1343b2"
SUCCESSOR_357_DIGESTS = {
    "verdify_api_runtime_login": "cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187",
    "verdify_ingestor_runtime_login": "05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007",
}
SUCCESSOR_357_MCP_DIGEST = "be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877"
SUCCESSOR_358 = "358-partial-days-and-empty-scores.sql"
SUCCESSOR_358_SHA256 = "2e8b968e939e3cba50db4d7306023daf1267273c98019c45f51ecea42c91bcb9"
SUCCESSOR_358_DIGESTS = {
    "verdify_api_runtime_login": "cd30aebfce6e0fb8ce5dddb9928898ee37a265977300b55a5a74fffcedc9b187",
    "verdify_ingestor_runtime_login": "05ded38977545f521e24c53d359a34be2f6711ffd0f2691750ce9c0bf2acc007",
}
SUCCESSOR_358_MCP_DIGEST = "be5bacbf64cf8d7f6d544c776692df55b9ff63cb7f482f259e3d24ae54c1a877"
# The TimescaleDB version before 323, then the migrations that move it, in order, and the version after each.
TIMESCALE_BEFORE_323 = "2.25.2"
TIMESCALE_UPDATES = (
    (SUCCESSOR_323, SUCCESSOR_323_SHA256, "2.29.2"),
    (SUCCESSOR_343, SUCCESSOR_343_SHA256, "2.29.3"),
)
# Exact emergency hotfix predecessor: the 262 receipt was resealed to this
# live digest while 263 was prepared. Only a pending 263 may admit either the
# original reviewed 262 pair or this pair; mixed receipt/live values fail.
SUCCESSOR_263_HOTFIX_PREDECESSOR_MCP_DIGEST = "c6e6952976cbc27f8342ae2304fb69ecdbec682c46ed1ddaeb8b7a00894d6bd7"


class DeliveryError(ValueError):
    """A locally authored, value-free diagnostic safe for the job log."""


def require(ok, message):
    if not ok:
        raise DeliveryError(message)


def reviewed_post_254(later, files=None):
    """Admit only the reviewed, ordered receipt successors after 254."""
    successors = [name for name in later if int(name[:3]) > 254]
    reviewed = (
        SUCCESSOR_255,
        SUCCESSOR_256,
        SUCCESSOR_257,
        SUCCESSOR_258,
        SUCCESSOR_259,
        SUCCESSOR_260,
        SUCCESSOR_261,
        SUCCESSOR_262,
        SUCCESSOR_263,
        SUCCESSOR_264,
        SUCCESSOR_265,
        SUCCESSOR_266,
        SUCCESSOR_267,
        SUCCESSOR_268,
        SUCCESSOR_269,
        SUCCESSOR_270,
        SUCCESSOR_271,
        SUCCESSOR_272,
        SUCCESSOR_273,
        SUCCESSOR_274,
        SUCCESSOR_275,
        SUCCESSOR_276,
        SUCCESSOR_277,
        SUCCESSOR_278,
        SUCCESSOR_279,
        SUCCESSOR_280,
        SUCCESSOR_281,
        SUCCESSOR_282,
        SUCCESSOR_283,
        SUCCESSOR_284,
        SUCCESSOR_285,
        SUCCESSOR_286,
        SUCCESSOR_287,
        SUCCESSOR_288,
        SUCCESSOR_289,
        SUCCESSOR_290,
        SUCCESSOR_291,
        SUCCESSOR_293,
        SUCCESSOR_294,
        SUCCESSOR_296,
        SUCCESSOR_301,
        SUCCESSOR_302,
        SUCCESSOR_303,
        SUCCESSOR_304,
        SUCCESSOR_305,
        SUCCESSOR_306,
        SUCCESSOR_307,
        SUCCESSOR_308,
        SUCCESSOR_309,
        SUCCESSOR_310,
        SUCCESSOR_311,
        SUCCESSOR_312,
        SUCCESSOR_313,
        SUCCESSOR_314,
        SUCCESSOR_315,
        SUCCESSOR_316,
        SUCCESSOR_317,
        SUCCESSOR_318,
        SUCCESSOR_319,
        SUCCESSOR_320,
        SUCCESSOR_321,
        SUCCESSOR_322,
        SUCCESSOR_323,
        SUCCESSOR_324,
        SUCCESSOR_325,
        SUCCESSOR_326,
        SUCCESSOR_327,
        SUCCESSOR_328,
        SUCCESSOR_329,
        SUCCESSOR_330,
        SUCCESSOR_331,
        SUCCESSOR_334,
        SUCCESSOR_335,
        SUCCESSOR_336,
        SUCCESSOR_337,
        SUCCESSOR_338,
        SUCCESSOR_339,
        SUCCESSOR_340,
        SUCCESSOR_341,
        SUCCESSOR_342,
        SUCCESSOR_343,
        SUCCESSOR_344,
        SUCCESSOR_345,
        SUCCESSOR_346,
        SUCCESSOR_347,
        SUCCESSOR_348,
        SUCCESSOR_349,
        SUCCESSOR_350,
        SUCCESSOR_351,
        SUCCESSOR_352,
        SUCCESSOR_353,
        SUCCESSOR_354,
        SUCCESSOR_355,
        SUCCESSOR_356,
        SUCCESSOR_357,
        SUCCESSOR_358,
    )
    require(successors == list(reviewed[: len(successors)]), "unreviewed post-254 receipt successor")
    if successors:
        require(SUCCESSOR_254 in later, "unreviewed post-254 receipt successor")
    if successors and files is not None:
        for name, sha in zip(
            reviewed,
            (
                SUCCESSOR_255_SHA256,
                SUCCESSOR_256_SHA256,
                SUCCESSOR_257_SHA256,
                SUCCESSOR_258_SHA256,
                SUCCESSOR_259_SHA256,
                SUCCESSOR_260_SHA256,
                SUCCESSOR_261_SHA256,
                SUCCESSOR_262_SHA256,
                SUCCESSOR_263_SHA256,
                SUCCESSOR_264_SHA256,
                SUCCESSOR_265_SHA256,
                SUCCESSOR_266_SHA256,
                SUCCESSOR_267_SHA256,
                SUCCESSOR_268_SHA256,
                SUCCESSOR_269_SHA256,
                SUCCESSOR_270_SHA256,
                SUCCESSOR_271_SHA256,
                SUCCESSOR_272_SHA256,
                SUCCESSOR_273_SHA256,
                SUCCESSOR_274_SHA256,
                SUCCESSOR_275_SHA256,
                SUCCESSOR_276_SHA256,
                SUCCESSOR_277_SHA256,
                SUCCESSOR_278_SHA256,
                SUCCESSOR_279_SHA256,
                SUCCESSOR_280_SHA256,
                SUCCESSOR_281_SHA256,
                SUCCESSOR_282_SHA256,
                SUCCESSOR_283_SHA256,
                SUCCESSOR_284_SHA256,
                SUCCESSOR_285_SHA256,
                SUCCESSOR_286_SHA256,
                SUCCESSOR_287_SHA256,
                SUCCESSOR_288_SHA256,
                SUCCESSOR_289_SHA256,
                SUCCESSOR_290_SHA256,
                SUCCESSOR_291_SHA256,
                SUCCESSOR_293_SHA256,
                SUCCESSOR_294_SHA256,
                SUCCESSOR_296_SHA256,
                SUCCESSOR_301_SHA256,
                SUCCESSOR_302_SHA256,
                SUCCESSOR_303_SHA256,
                SUCCESSOR_304_SHA256,
                SUCCESSOR_305_SHA256,
                SUCCESSOR_306_SHA256,
                SUCCESSOR_307_SHA256,
                SUCCESSOR_308_SHA256,
                SUCCESSOR_309_SHA256,
                SUCCESSOR_310_SHA256,
                SUCCESSOR_311_SHA256,
                SUCCESSOR_312_SHA256,
                SUCCESSOR_313_SHA256,
                SUCCESSOR_314_SHA256,
                SUCCESSOR_315_SHA256,
                SUCCESSOR_316_SHA256,
                SUCCESSOR_317_SHA256,
                SUCCESSOR_318_SHA256,
                SUCCESSOR_319_SHA256,
                SUCCESSOR_320_SHA256,
                SUCCESSOR_321_SHA256,
                SUCCESSOR_322_SHA256,
                SUCCESSOR_323_SHA256,
                SUCCESSOR_324_SHA256,
                SUCCESSOR_325_SHA256,
                SUCCESSOR_326_SHA256,
                SUCCESSOR_327_SHA256,
                SUCCESSOR_328_SHA256,
                SUCCESSOR_329_SHA256,
                SUCCESSOR_330_SHA256,
                SUCCESSOR_331_SHA256,
                SUCCESSOR_334_SHA256,
                SUCCESSOR_335_SHA256,
                SUCCESSOR_336_SHA256,
                SUCCESSOR_337_SHA256,
                SUCCESSOR_338_SHA256,
                SUCCESSOR_339_SHA256,
                SUCCESSOR_340_SHA256,
                SUCCESSOR_341_SHA256,
                SUCCESSOR_342_SHA256,
                SUCCESSOR_343_SHA256,
                SUCCESSOR_344_SHA256,
                SUCCESSOR_345_SHA256,
                SUCCESSOR_346_SHA256,
                SUCCESSOR_347_SHA256,
                SUCCESSOR_348_SHA256,
                SUCCESSOR_349_SHA256,
                SUCCESSOR_350_SHA256,
                SUCCESSOR_351_SHA256,
                SUCCESSOR_352_SHA256,
                SUCCESSOR_353_SHA256,
                SUCCESSOR_354_SHA256,
                SUCCESSOR_355_SHA256,
                SUCCESSOR_356_SHA256,
                SUCCESSOR_357_SHA256,
                SUCCESSOR_358_SHA256,
            ),
            strict=True,
        ):
            if name in successors:
                require(files.get(name) == sha, f"reviewed {name[:3]} successor source drift")


def inventory(directory):
    require(directory.is_dir(), "migration directory unavailable")
    files = {}
    for path in sorted(directory.glob("*.sql")):
        require(path.is_file() and not path.is_symlink(), "migration must be a regular file")
        require(re.fullmatch(r"[0-9][a-zA-Z0-9._-]*\.sql", path.name), "invalid migration filename")
        raw = path.read_bytes()
        installed = ROOT / "db/migrations" / path.name
        require(installed.is_file() and raw == installed.read_bytes(), "inventory differs from image source")
        files[path.name] = hashlib.sha256(raw).hexdigest()
    cohort = {name: sha for name, sha in files.items() if re.match(r"24[1-7]", name)}
    require(cohort == transition.MIGRATIONS, "complete exact C0 inventory required")
    transition.checked_sources()
    return files


def load_contract(environment, *, plan):
    filename = environment.get("VERDIFY_C0_BOUNDARY_CONTRACT", "")
    pin = environment.get("VERDIFY_C0_BOUNDARY_CONTRACT_SHA256", "")
    if plan and not filename and not pin:
        return None, None
    require(filename and pin, "C0 requires a reviewed contract and independent hash pin")
    require(transition.is_hash(pin), "invalid contract hash pin")
    contract, actual = transition.boundary.read_snapshot(Path(filename))
    require(actual == pin, "contract does not match reviewed hash pin")
    transition.validate(contract)
    return contract, actual


def psql(sql, environment):
    for key in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASS"):
        require(environment.get(key), "required database binding missing")
    env = dict(environment)
    env["PGPASSWORD"] = env["DB_PASS"]
    env["PGOPTIONS"] = (
        "-c statement_timeout=15min -c lock_timeout=30s "
        "-c idle_in_transaction_session_timeout=5min -c search_path=pg_catalog,public,pg_temp"
    )
    command = [
        "psql",
        "-X",
        "-qAt",
        "-v",
        "ON_ERROR_STOP=1",
        "-v",
        "VERBOSITY=verbose",
        "-h",
        env["DB_HOST"],
        "-p",
        env.get("DB_PORT", "5432"),
        "-U",
        env["DB_USER"],
        "-d",
        env["DB_NAME"],
    ]
    result = subprocess.run(command, input=sql, env=env, text=True, capture_output=True, timeout=1200)
    if result.returncode:
        # Server errors can contain row values, SQL context or credentials.
        # Preserve only a syntactically bounded SQLSTATE, never raw stdout/stderr.
        state = re.search(r"(?:ERROR|FATAL):\s+([A-Z0-9]{5}):", result.stderr)
        raise DeliveryError("database command refused" + (f" (SQLSTATE {state.group(1)})" if state else ""))
    return result.stdout.strip()


def resource_timescale_version(rows):
    """The TimescaleDB version the resource contract requires: the one that the newest stamped update left."""
    version = TIMESCALE_BEFORE_323
    for name, sha, after in TIMESCALE_UPDATES:
        row = rows.get(("db/migrations", "db/migrations/" + name))
        if row is not None:
            require(row.get("sha256") == sha, f"reviewed {name[:3]} successor source drift")
            version = after
    return version


def ledger_rows(environment):
    raw = psql(LEDGER_SQL, environment)
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        raise DeliveryError("invalid ledger readback") from None
    require(isinstance(rows, list), "invalid ledger readback")
    result = {}
    for row in rows:
        require(
            isinstance(row, dict) and set(row) == {"source", "filename", "seq", "sha256", "stamp_method"},
            "invalid ledger row",
        )
        require(isinstance(row["source"], str) and isinstance(row["filename"], str), "invalid ledger identity")
        key = (row["source"], row["filename"])
        require(key not in result, "duplicate ledger identity")
        result[key] = row
    return result


def verify_inventory_ledger(files, rows, *, after=False, version=transition.VERSION):
    migrations = transition.release_migrations(version)
    pending = 0
    for name, sha in files.items():
        row = rows.get(("db/migrations", "db/migrations/" + name))
        if name in migrations:
            if row is None:
                pending += 1
                require(not after, "C0 stamp missing after transaction")
            else:
                require(
                    row["sha256"] == sha and row["seq"] == int(name[:3]) and row["stamp_method"] == "runner",
                    "C0 stamp is not exact",
                )
        else:
            require(row is not None, "pending migration outside the qualified C0 bundle")
            require(
                row["sha256"] == sha or (row["sha256"] is None and row["stamp_method"] == "baseline"),
                "prior image/ledger source mismatch",
            )
    require(pending in (0, len(migrations)), "partial C0 release must not resume per-file")
    return pending


def successor_probe(contract):
    migrations = transition.release_migrations(contract["version"])
    member = (
        "source='db/migrations' AND filename IN ("
        + ",".join(transition.literal("db/migrations/" + name) for name in migrations)
        + ")"
    )
    return f"""BEGIN READ ONLY;
SET LOCAL search_path = pg_catalog, pg_temp;
SET LOCAL statement_timeout = '30s';
DO $c0_delivery_readback$
DECLARE v_digest text;
BEGIN
    {transition.function_guard(contract["version"])}
    {transition.ledger_shape_guard()}
    IF ({transition.ledger_digest_sql("NOT (" + member + ")")})
        IS DISTINCT FROM '{contract["predecessor_ledger_sha256"]}'
        OR (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts) <> 2 THEN
        RAISE EXCEPTION 'C0 delivery readback refuses predecessor ledger or receipt count drift';
    END IF;
    {transition.digest_guard(contract["after"], contract["after"])}
END;
$c0_delivery_readback$;
COMMIT;"""


def completed_resource_successor(files, rows, contract):
    """Admit the first post-C0 migration only after all nine exact C0 stamps."""
    if contract is None or contract["version"] != transition.RESOURCE_VERSION or SUCCESSOR_249 not in files:
        return False
    migrations = transition.release_migrations(contract["version"])
    if not all(rows.get(("db/migrations", "db/migrations/" + name)) is not None for name in migrations):
        return False
    require(files[SUCCESSOR_249] == SUCCESSOR_249_SHA256, "reviewed successor source drift")
    prior = {name: sha for name, sha in files.items() if int(name[:3]) < 249}
    require(verify_inventory_ledger(prior, rows, version=contract["version"]) == 0, "C0 predecessor incomplete")
    require(
        all(rows.get(("db/migrations", "db/migrations/" + name)) is not None for name in prior),
        "pending migration outside reviewed successor",
    )
    row = rows.get(("db/migrations", "db/migrations/" + SUCCESSOR_249))
    if row is not None:
        require(
            row["sha256"] == SUCCESSOR_249_SHA256 and row["seq"] == 249 and row["stamp_method"] == "runner",
            "successor stamp is not exact",
        )
    return True


def post_249_inventory(files, rows):
    """Admit only an ordered, exact ledger prefix of ordinary successors."""
    later = {name: sha for name, sha in files.items() if int(name[:3]) >= 250}
    for name in later:
        require(re.fullmatch(r"[0-9]{3}[a-zA-Z]?-[a-zA-Z0-9._-]+\.sql", name), "invalid post-249 migration filename")
    require(
        not any(
            source == "db/migrations"
            and row["seq"] is not None
            and row["seq"] >= 250
            and filename.removeprefix("db/migrations/") not in later
            for (source, filename), row in rows.items()
        ),
        "post-249 ledger source absent from inventory",
    )
    pending = False
    for name, sha in sorted(later.items()):
        row = rows.get(("db/migrations", "db/migrations/" + name))
        if row is None:
            pending = True
            continue
        require(not pending, "post-249 ledger has an out-of-order stamp")
        require(
            row["sha256"] == sha and row["seq"] == int(name[:3]) and row["stamp_method"] == "runner",
            "post-249 stamp is not exact",
        )
    return later


def verify_post_249(contract, environment, *, later=(), hotfix_predecessor_263=False):
    """The frozen C0 after digest legitimately changes at the reviewed grant."""
    reviewed_post_254(later)
    if hotfix_predecessor_263:
        require(
            SUCCESSOR_262 in later and SUCCESSOR_263 not in later, "263 hotfix predecessor requires exact applied 262"
        )
    migrations = transition.release_migrations(contract["version"])
    excluded = ["db/migrations/" + name for name in migrations] + ["db/migrations/" + SUCCESSOR_249]
    excluded += ["db/migrations/" + name for name in later]
    member = "source='db/migrations' AND filename IN (" + ",".join(map(transition.literal, excluded)) + ")"
    digest = psql(
        "BEGIN READ ONLY; SET LOCAL statement_timeout='30s'; "
        + transition.ledger_digest_sql("NOT (" + member + ")")
        + "; COMMIT;",
        environment,
    )
    require(digest == contract["predecessor_ledger_sha256"], "post-C0 predecessor ledger drift")
    # Later migrations may intentionally change ordinary runtime grants. The
    # exact 249 boundary is checked before the first one. Every reviewed
    # receipt successor advances both runtime digests with an exact source pin.
    sql = """BEGIN READ ONLY;
SET LOCAL statement_timeout='30s';
SELECT jsonb_build_object(
    'api', encode(public.fn_runtime_ordinary_boundary_digest('verdify_api_runtime_login'), 'hex'),
    'ingestor', encode(public.fn_runtime_ordinary_boundary_digest('verdify_ingestor_runtime_login'), 'hex'),
    'api_receipt', (SELECT encode(boundary_sha256, 'hex') FROM public.runtime_ordinary_login_attestation_receipts
                    WHERE login_name='verdify_api_runtime_login'),
    'ingestor_receipt', (SELECT encode(boundary_sha256, 'hex') FROM public.runtime_ordinary_login_attestation_receipts
                         WHERE login_name='verdify_ingestor_runtime_login'),
    'receipt_count', (SELECT count(*) FROM public.runtime_ordinary_login_attestation_receipts),
    'column_update', (SELECT has_column_privilege('verdify_ingestor_runtime_login', 'public.daily_summary',
                                                  a.attname::text, 'UPDATE')
                        FROM pg_attribute a
                       WHERE a.attrelid = 'public.daily_summary'::regclass
                         AND a.attname = 'climate_observed_minute_metrics' AND NOT a.attisdropped),
    'table_update', has_table_privilege('verdify_ingestor_runtime_login', 'public.daily_summary', 'UPDATE'));
COMMIT;"""
    state = json.loads(psql(sql, environment))
    expected = {
        "api": SUCCESSOR_249_DIGESTS["verdify_api_runtime_login"],
        "ingestor": SUCCESSOR_249_DIGESTS["verdify_ingestor_runtime_login"],
        "api_receipt": SUCCESSOR_249_DIGESTS["verdify_api_runtime_login"],
        "ingestor_receipt": SUCCESSOR_249_DIGESTS["verdify_ingestor_runtime_login"],
        "receipt_count": 2,
        "column_update": True,
        "table_update": False,
    }
    # Migration 309 (#1623) drops daily_summary.climate_observed_minute_metrics with the
    # retired observed-minute diagnostic; from then on the 249 column grant has nothing to name.
    if any(int(name[:3]) >= OBSERVED_MINUTE_COLUMN_DROP_SEQ for name in later):
        expected["column_update"] = None
    for name, digests in (
        (SUCCESSOR_254, SUCCESSOR_254_DIGESTS),
        (SUCCESSOR_255, SUCCESSOR_255_DIGESTS),
        (SUCCESSOR_256, SUCCESSOR_256_DIGESTS),
        (SUCCESSOR_257, SUCCESSOR_257_DIGESTS),
        (SUCCESSOR_258, SUCCESSOR_258_DIGESTS),
        (SUCCESSOR_259, SUCCESSOR_259_DIGESTS),
        (SUCCESSOR_260, SUCCESSOR_260_DIGESTS),
        (SUCCESSOR_261, SUCCESSOR_261_DIGESTS),
        (SUCCESSOR_262, SUCCESSOR_262_DIGESTS),
        (SUCCESSOR_263, SUCCESSOR_263_DIGESTS),
        (SUCCESSOR_264, SUCCESSOR_264_DIGESTS),
        (SUCCESSOR_265, SUCCESSOR_265_DIGESTS),
        (SUCCESSOR_266, SUCCESSOR_266_DIGESTS),
        (SUCCESSOR_267, SUCCESSOR_267_DIGESTS),
        (SUCCESSOR_268, SUCCESSOR_268_DIGESTS),
        (SUCCESSOR_269, SUCCESSOR_269_DIGESTS),
        (SUCCESSOR_270, SUCCESSOR_270_DIGESTS),
        (SUCCESSOR_271, SUCCESSOR_271_DIGESTS),
        (SUCCESSOR_272, SUCCESSOR_272_DIGESTS),
        (SUCCESSOR_273, SUCCESSOR_273_DIGESTS),
        (SUCCESSOR_274, SUCCESSOR_274_DIGESTS),
        (SUCCESSOR_275, SUCCESSOR_275_DIGESTS),
        (SUCCESSOR_276, SUCCESSOR_276_DIGESTS),
        (SUCCESSOR_277, SUCCESSOR_277_DIGESTS),
        (SUCCESSOR_278, SUCCESSOR_278_DIGESTS),
        (SUCCESSOR_279, SUCCESSOR_279_DIGESTS),
        (SUCCESSOR_280, SUCCESSOR_280_DIGESTS),
        (SUCCESSOR_281, SUCCESSOR_281_DIGESTS),
        (SUCCESSOR_282, SUCCESSOR_282_DIGESTS),
        (SUCCESSOR_283, SUCCESSOR_283_DIGESTS),
        (SUCCESSOR_284, SUCCESSOR_284_DIGESTS),
        (SUCCESSOR_285, SUCCESSOR_285_DIGESTS),
        (SUCCESSOR_286, SUCCESSOR_286_DIGESTS),
        (SUCCESSOR_287, SUCCESSOR_287_DIGESTS),
        (SUCCESSOR_288, SUCCESSOR_288_DIGESTS),
        (SUCCESSOR_289, SUCCESSOR_289_DIGESTS),
        (SUCCESSOR_290, SUCCESSOR_290_DIGESTS),
        (SUCCESSOR_291, SUCCESSOR_291_DIGESTS),
        (SUCCESSOR_293, SUCCESSOR_293_DIGESTS),
        (SUCCESSOR_294, SUCCESSOR_294_DIGESTS),
        (SUCCESSOR_296, SUCCESSOR_296_DIGESTS),
        (SUCCESSOR_301, SUCCESSOR_301_DIGESTS),
        (SUCCESSOR_302, SUCCESSOR_302_DIGESTS),
        (SUCCESSOR_303, SUCCESSOR_303_DIGESTS),
        (SUCCESSOR_304, SUCCESSOR_304_DIGESTS),
        (SUCCESSOR_305, SUCCESSOR_305_DIGESTS),
        (SUCCESSOR_306, SUCCESSOR_306_DIGESTS),
        (SUCCESSOR_307, SUCCESSOR_307_DIGESTS),
        (SUCCESSOR_308, SUCCESSOR_308_DIGESTS),
        (SUCCESSOR_309, SUCCESSOR_309_DIGESTS),
        (SUCCESSOR_310, SUCCESSOR_310_DIGESTS),
        (SUCCESSOR_311, SUCCESSOR_311_DIGESTS),
        (SUCCESSOR_312, SUCCESSOR_312_DIGESTS),
        (SUCCESSOR_313, SUCCESSOR_313_DIGESTS),
        (SUCCESSOR_314, SUCCESSOR_314_DIGESTS),
        (SUCCESSOR_315, SUCCESSOR_315_DIGESTS),
        (SUCCESSOR_316, SUCCESSOR_316_DIGESTS),
        (SUCCESSOR_317, SUCCESSOR_317_DIGESTS),
        (SUCCESSOR_318, SUCCESSOR_318_DIGESTS),
        (SUCCESSOR_319, SUCCESSOR_319_DIGESTS),
        (SUCCESSOR_320, SUCCESSOR_320_DIGESTS),
        (SUCCESSOR_321, SUCCESSOR_321_DIGESTS),
        (SUCCESSOR_322, SUCCESSOR_322_DIGESTS),
        (SUCCESSOR_323, SUCCESSOR_323_DIGESTS),
        (SUCCESSOR_324, SUCCESSOR_324_DIGESTS),
        (SUCCESSOR_325, SUCCESSOR_325_DIGESTS),
        (SUCCESSOR_326, SUCCESSOR_326_DIGESTS),
        (SUCCESSOR_327, SUCCESSOR_327_DIGESTS),
        (SUCCESSOR_328, SUCCESSOR_328_DIGESTS),
        (SUCCESSOR_329, SUCCESSOR_329_DIGESTS),
        (SUCCESSOR_330, SUCCESSOR_330_DIGESTS),
        (SUCCESSOR_331, SUCCESSOR_331_DIGESTS),
        (SUCCESSOR_334, SUCCESSOR_334_DIGESTS),
        (SUCCESSOR_335, SUCCESSOR_335_DIGESTS),
        (SUCCESSOR_336, SUCCESSOR_336_DIGESTS),
        (SUCCESSOR_337, SUCCESSOR_337_DIGESTS),
        (SUCCESSOR_338, SUCCESSOR_338_DIGESTS),
        (SUCCESSOR_339, SUCCESSOR_339_DIGESTS),
        (SUCCESSOR_340, SUCCESSOR_340_DIGESTS),
        (SUCCESSOR_341, SUCCESSOR_341_DIGESTS),
        (SUCCESSOR_342, SUCCESSOR_342_DIGESTS),
        (SUCCESSOR_343, SUCCESSOR_343_DIGESTS),
        (SUCCESSOR_344, SUCCESSOR_344_DIGESTS),
        (SUCCESSOR_345, SUCCESSOR_345_DIGESTS),
        (SUCCESSOR_346, SUCCESSOR_346_DIGESTS),
        (SUCCESSOR_347, SUCCESSOR_347_DIGESTS),
        (SUCCESSOR_348, SUCCESSOR_348_DIGESTS),
        (SUCCESSOR_349, SUCCESSOR_349_DIGESTS),
        (SUCCESSOR_350, SUCCESSOR_350_DIGESTS),
        (SUCCESSOR_351, SUCCESSOR_351_DIGESTS),
        (SUCCESSOR_352, SUCCESSOR_352_DIGESTS),
        (SUCCESSOR_353, SUCCESSOR_353_DIGESTS),
        (SUCCESSOR_354, SUCCESSOR_354_DIGESTS),
        (SUCCESSOR_355, SUCCESSOR_355_DIGESTS),
        (SUCCESSOR_356, SUCCESSOR_356_DIGESTS),
        (SUCCESSOR_357, SUCCESSOR_357_DIGESTS),
        (SUCCESSOR_358, SUCCESSOR_358_DIGESTS),
    ):
        if name in later:
            expected["api"] = expected["api_receipt"] = digests["verdify_api_runtime_login"]
            expected["ingestor"] = expected["ingestor_receipt"] = digests["verdify_ingestor_runtime_login"]
    if later and SUCCESSOR_254 not in later:
        state.pop("api", None)
        state.pop("ingestor", None)
        expected.pop("api")
        expected.pop("ingestor")
    require(state == expected, "reviewed post-249 boundary is not exact")
    if SUCCESSOR_259 in later:
        mcp_sql = """BEGIN READ ONLY;
SET LOCAL statement_timeout='30s';
SELECT jsonb_build_object(
    'mcp', encode(public.fn_mcp_runtime_boundary_digest(), 'hex'),
    'mcp_receipt', (SELECT encode(boundary_sha256, 'hex')
                      FROM public.mcp_runtime_boundary_receipt WHERE singleton),
    'mcp_login', (SELECT rolcanlogin AND rolinherit AND NOT rolsuper
                    FROM pg_roles WHERE rolname='verdify_mcp_runtime_login'),
    'mcp_arm_read', coalesce(has_table_privilege('verdify_mcp_runtime_login',
                        to_regclass('public.control_assignments'), 'SELECT'), false),
    'mcp_experiment_read', coalesce(has_table_privilege('verdify_mcp_runtime_login',
                        to_regclass('public.control_experiments'), 'SELECT'), false),
    'outcome_scorecard', to_regprocedure('public.fn_climate_action_daily_scorecard(date)') IS NOT NULL,
    'outcome_scorecard_exec', coalesce(has_function_privilege(
         'verdify_mcp_runtime_login',
         to_regprocedure('public.fn_climate_action_daily_scorecard(date)'), 'EXECUTE'), false),
    'outcome_band_exec', has_function_privilege('verdify_mcp_runtime_login',
         'public.fn_crop_band_value(text,text,timestamptz,text,text,text)', 'EXECUTE'),
    'outcome_season_exec', has_function_privilege('verdify_mcp_runtime_login',
         'public.fn_current_season()', 'EXECUTE'),
    'outcome_zone_exec', has_function_privilege('verdify_mcp_runtime_login',
         'public.fn_zone_vpd_targets(timestamptz)', 'EXECUTE'),
    'outcome_anchor_read', has_table_privilege('verdify_mcp_runtime_login',
         'public.crop_band_anchors', 'SELECT'),
    'outcome_profile_read', has_table_privilege('verdify_mcp_runtime_login',
         'public.crop_target_profiles', 'SELECT'));
COMMIT;"""
        mcp_state = json.loads(psql(mcp_sql, environment))
        repaired = SUCCESSOR_260 in later
        acl_repaired = SUCCESSOR_261 in later
        native_ledger = SUCCESSOR_262 in later
        stable_chunks = SUCCESSOR_263 in later
        facility_closure = SUCCESSOR_264 in later
        expected_mcp = (
            SUCCESSOR_264_MCP_DIGEST
            if facility_closure
            else SUCCESSOR_263_MCP_DIGEST
            if stable_chunks
            else SUCCESSOR_262_MCP_DIGEST
            if native_ledger
            else SUCCESSOR_261_MCP_DIGEST
            if acl_repaired
            else (SUCCESSOR_260_MCP_DIGEST if repaired else SUCCESSOR_259_MCP_DIGEST)
        )
        if SUCCESSOR_272 in later:
            expected_mcp = SUCCESSOR_272_MCP_DIGEST
        if SUCCESSOR_273 in later:
            expected_mcp = SUCCESSOR_273_MCP_DIGEST
        if SUCCESSOR_274 in later:
            expected_mcp = SUCCESSOR_274_MCP_DIGEST
        if SUCCESSOR_275 in later:
            expected_mcp = SUCCESSOR_275_MCP_DIGEST
        if SUCCESSOR_276 in later:
            expected_mcp = SUCCESSOR_276_MCP_DIGEST
        if SUCCESSOR_277 in later:
            expected_mcp = SUCCESSOR_277_MCP_DIGEST
        if SUCCESSOR_278 in later:
            expected_mcp = SUCCESSOR_278_MCP_DIGEST
        if SUCCESSOR_279 in later:
            expected_mcp = SUCCESSOR_279_MCP_DIGEST
        if SUCCESSOR_280 in later:
            expected_mcp = SUCCESSOR_280_MCP_DIGEST
        if SUCCESSOR_281 in later:
            expected_mcp = SUCCESSOR_281_MCP_DIGEST
        if SUCCESSOR_282 in later:
            expected_mcp = SUCCESSOR_282_MCP_DIGEST
        if SUCCESSOR_283 in later:
            expected_mcp = SUCCESSOR_283_MCP_DIGEST
        if SUCCESSOR_284 in later:
            expected_mcp = SUCCESSOR_284_MCP_DIGEST
        if SUCCESSOR_285 in later:
            expected_mcp = SUCCESSOR_285_MCP_DIGEST
        if SUCCESSOR_286 in later:
            expected_mcp = SUCCESSOR_286_MCP_DIGEST
        if SUCCESSOR_287 in later:
            expected_mcp = SUCCESSOR_287_MCP_DIGEST
        if SUCCESSOR_288 in later:
            expected_mcp = SUCCESSOR_288_MCP_DIGEST
        if SUCCESSOR_289 in later:
            expected_mcp = SUCCESSOR_289_MCP_DIGEST
        if SUCCESSOR_290 in later:
            expected_mcp = SUCCESSOR_290_MCP_DIGEST
        if SUCCESSOR_291 in later:
            expected_mcp = SUCCESSOR_291_MCP_DIGEST
        if SUCCESSOR_293 in later:
            expected_mcp = SUCCESSOR_293_MCP_DIGEST
        if SUCCESSOR_294 in later:
            expected_mcp = SUCCESSOR_294_MCP_DIGEST
        if SUCCESSOR_296 in later:
            expected_mcp = SUCCESSOR_296_MCP_DIGEST
        if SUCCESSOR_301 in later:
            expected_mcp = SUCCESSOR_301_MCP_DIGEST
        if SUCCESSOR_302 in later:
            expected_mcp = SUCCESSOR_302_MCP_DIGEST
        if SUCCESSOR_303 in later:
            expected_mcp = SUCCESSOR_303_MCP_DIGEST
        if SUCCESSOR_304 in later:
            expected_mcp = SUCCESSOR_304_MCP_DIGEST
        if SUCCESSOR_305 in later:
            expected_mcp = SUCCESSOR_305_MCP_DIGEST
        if SUCCESSOR_306 in later:
            expected_mcp = SUCCESSOR_306_MCP_DIGEST
        if SUCCESSOR_307 in later:
            expected_mcp = SUCCESSOR_307_MCP_DIGEST
        if SUCCESSOR_308 in later:
            expected_mcp = SUCCESSOR_308_MCP_DIGEST
        if SUCCESSOR_309 in later:
            expected_mcp = SUCCESSOR_309_MCP_DIGEST
        if SUCCESSOR_310 in later:
            expected_mcp = SUCCESSOR_310_MCP_DIGEST
        if SUCCESSOR_311 in later:
            expected_mcp = SUCCESSOR_311_MCP_DIGEST
        if SUCCESSOR_312 in later:
            expected_mcp = SUCCESSOR_312_MCP_DIGEST
        if SUCCESSOR_313 in later:
            expected_mcp = SUCCESSOR_313_MCP_DIGEST
        if SUCCESSOR_314 in later:
            expected_mcp = SUCCESSOR_314_MCP_DIGEST
        if SUCCESSOR_315 in later:
            expected_mcp = SUCCESSOR_315_MCP_DIGEST
        if SUCCESSOR_316 in later:
            expected_mcp = SUCCESSOR_316_MCP_DIGEST
        if SUCCESSOR_317 in later:
            expected_mcp = SUCCESSOR_317_MCP_DIGEST
        if SUCCESSOR_318 in later:
            expected_mcp = SUCCESSOR_318_MCP_DIGEST
        if SUCCESSOR_319 in later:
            expected_mcp = SUCCESSOR_319_MCP_DIGEST
        if SUCCESSOR_320 in later:
            expected_mcp = SUCCESSOR_320_MCP_DIGEST
        if SUCCESSOR_321 in later:
            expected_mcp = SUCCESSOR_321_MCP_DIGEST
        if SUCCESSOR_322 in later:
            expected_mcp = SUCCESSOR_322_MCP_DIGEST
        if SUCCESSOR_323 in later:
            expected_mcp = SUCCESSOR_323_MCP_DIGEST
        if SUCCESSOR_324 in later:
            expected_mcp = SUCCESSOR_324_MCP_DIGEST
        if SUCCESSOR_325 in later:
            expected_mcp = SUCCESSOR_325_MCP_DIGEST
        if SUCCESSOR_326 in later:
            expected_mcp = SUCCESSOR_326_MCP_DIGEST
        if SUCCESSOR_327 in later:
            expected_mcp = SUCCESSOR_327_MCP_DIGEST
        if SUCCESSOR_328 in later:
            expected_mcp = SUCCESSOR_328_MCP_DIGEST
        if SUCCESSOR_329 in later:
            expected_mcp = SUCCESSOR_329_MCP_DIGEST
        if SUCCESSOR_330 in later:
            expected_mcp = SUCCESSOR_330_MCP_DIGEST
        if SUCCESSOR_331 in later:
            expected_mcp = SUCCESSOR_331_MCP_DIGEST
        if SUCCESSOR_334 in later:
            expected_mcp = SUCCESSOR_334_MCP_DIGEST
        if SUCCESSOR_335 in later:
            expected_mcp = SUCCESSOR_335_MCP_DIGEST
        if SUCCESSOR_336 in later:
            expected_mcp = SUCCESSOR_336_MCP_DIGEST
        if SUCCESSOR_337 in later:
            expected_mcp = SUCCESSOR_337_MCP_DIGEST
        if SUCCESSOR_338 in later:
            expected_mcp = SUCCESSOR_338_MCP_DIGEST
        if SUCCESSOR_339 in later:
            expected_mcp = SUCCESSOR_339_MCP_DIGEST
        if SUCCESSOR_340 in later:
            expected_mcp = SUCCESSOR_340_MCP_DIGEST
        if SUCCESSOR_341 in later:
            expected_mcp = SUCCESSOR_341_MCP_DIGEST
        if SUCCESSOR_342 in later:
            expected_mcp = SUCCESSOR_342_MCP_DIGEST
        if SUCCESSOR_343 in later:
            expected_mcp = SUCCESSOR_343_MCP_DIGEST
        if SUCCESSOR_344 in later:
            expected_mcp = SUCCESSOR_344_MCP_DIGEST
        if SUCCESSOR_345 in later:
            expected_mcp = SUCCESSOR_345_MCP_DIGEST
        if SUCCESSOR_346 in later:
            expected_mcp = SUCCESSOR_346_MCP_DIGEST
        if SUCCESSOR_347 in later:
            expected_mcp = SUCCESSOR_347_MCP_DIGEST
        if SUCCESSOR_348 in later:
            expected_mcp = SUCCESSOR_348_MCP_DIGEST
        if SUCCESSOR_349 in later:
            expected_mcp = SUCCESSOR_349_MCP_DIGEST
        if SUCCESSOR_350 in later:
            expected_mcp = SUCCESSOR_350_MCP_DIGEST
        if SUCCESSOR_351 in later:
            expected_mcp = SUCCESSOR_351_MCP_DIGEST
        if SUCCESSOR_352 in later:
            expected_mcp = SUCCESSOR_352_MCP_DIGEST
        if SUCCESSOR_353 in later:
            expected_mcp = SUCCESSOR_353_MCP_DIGEST
        if SUCCESSOR_354 in later:
            expected_mcp = SUCCESSOR_354_MCP_DIGEST
        if SUCCESSOR_355 in later:
            expected_mcp = SUCCESSOR_355_MCP_DIGEST
        if SUCCESSOR_356 in later:
            expected_mcp = SUCCESSOR_356_MCP_DIGEST
        if SUCCESSOR_357 in later:
            expected_mcp = SUCCESSOR_357_MCP_DIGEST
        if SUCCESSOR_358 in later:
            expected_mcp = SUCCESSOR_358_MCP_DIGEST
        if hotfix_predecessor_263:
            require(
                mcp_state.get("mcp")
                in {
                    SUCCESSOR_262_MCP_DIGEST,
                    SUCCESSOR_263_HOTFIX_PREDECESSOR_MCP_DIGEST,
                }
                and mcp_state.get("mcp_receipt") == mcp_state.get("mcp"),
                "263 predecessor MCP boundary is not exact",
            )
            expected_mcp = mcp_state["mcp"]
        require(
            mcp_state
            == {
                "mcp": expected_mcp,
                "mcp_receipt": expected_mcp,
                "mcp_login": True,
                "mcp_arm_read": False,
                "mcp_experiment_read": False,
                "outcome_scorecard": repaired,
                "outcome_scorecard_exec": repaired,
                "outcome_band_exec": acl_repaired,
                "outcome_season_exec": acl_repaired,
                "outcome_zone_exec": acl_repaired,
                "outcome_anchor_read": acl_repaired,
                "outcome_profile_read": acl_repaired,
            },
            "reviewed MCP ordinary boundary is not exact",
        )


def run_successor_249(directory, environment, *, plan):
    runner = ROOT / "db/apply-migrations.sh"
    if not runner.is_file():
        runner = Path("/usr/local/bin/apply-migrations.sh")
    require(runner.is_file(), "ledgered successor runner missing")
    with tempfile.TemporaryDirectory(prefix="verdify-c0-successor-") as temporary:
        shutil.copyfile(directory / SUCCESSOR_249, Path(temporary) / SUCCESSOR_249)
        env = dict(environment, VERDIFY_MIGRATIONS_DIR=temporary)
        command = ["sh", str(runner)] + (["--plan"] if plan else [])
        result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=1200)
        require(result.returncode == 0, "ledgered successor runner failed")


def run_post_249(directory, later, environment, *, plan):
    if not later:
        return
    runner = ROOT / "db/apply-migrations.sh"
    if not runner.is_file():
        runner = Path("/usr/local/bin/apply-migrations.sh")
    require(runner.is_file(), "ledgered post-249 runner missing")
    with tempfile.TemporaryDirectory(prefix="verdify-post-249-") as temporary:
        for name in sorted(later):
            shutil.copyfile(directory / name, Path(temporary) / name)
        env = dict(environment, VERDIFY_MIGRATIONS_DIR=temporary)
        command = ["sh", str(runner)] + (["--plan"] if plan else [])
        result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=3600)
        if result.returncode != 0:
            # The log of the hook says why scripts/first-command-guard.py refused: its line names values of the
            # catalog, the cluster and the backup pair. Every other line may hold a raw database error and stays out.
            for line in result.stderr.splitlines():
                if line.startswith("first-command guard refused: "):
                    print(line, file=sys.stderr)
            # Only report a known inventory name and bounded codes, never the SQL or row data.
            detail = f"runner exit {result.returncode}"
            for line in reversed(result.stderr.splitlines()):
                failure = re.match(r"\[apply-migrations\] FATAL: ([\w.-]+\.sql)(?::| FAILED \(psql exit (\d+)\))", line)
                if failure and failure[1] in later:
                    code = f"psql exit {failure[2]}" if failure[2] else detail
                    detail = f"{failure[1]}, {code}"
                    break
            state = re.search(r"(?:ERROR|FATAL):\s+([A-Z0-9]{5}):", result.stderr)
            if state:
                detail += f", SQLSTATE {state[1]}"
            raise DeliveryError(f"ledgered post-249 runner failed ({detail})")


def deliver_resource_successor(directory, files, rows, contract, environment, *, plan):
    later = post_249_inventory(files, rows)
    reviewed_post_254(later, files)
    pending_later = [name for name in later if ("db/migrations", "db/migrations/" + name) not in rows]
    row = rows.get(("db/migrations", "db/migrations/" + SUCCESSOR_249))
    if row is not None:
        applied_later = [name for name in later if rows.get(("db/migrations", "db/migrations/" + name))]
        verify_post_249(
            contract,
            environment,
            later=applied_later,
            hotfix_predecessor_263=(SUCCESSOR_262 in applied_later and SUCCESSOR_263 in pending_later),
        )
        print("Post-C0 migration 249 verified.")
    else:
        psql(successor_probe(contract), environment)
        run_successor_249(directory, environment, plan=plan)
        if not plan:
            after_rows = ledger_rows(environment)
            require(completed_resource_successor(files, after_rows, contract), "successor ledger readback failed")
            require(
                after_rows.get(("db/migrations", "db/migrations/" + SUCCESSOR_249)) is not None,
                "successor stamp missing after transaction",
            )
            verify_post_249(contract, environment)
            print("Post-C0 migration 249 committed with exact grant, receipts and ledger stamp.")
        else:
            print("C0 successor PLAN: reviewed migration 249; no writes.")
    if later:
        if pending_later or plan:
            run_post_249(directory, later, environment, plan=plan)
        if not plan:
            after_rows = ledger_rows(environment)
            require(len(post_249_inventory(files, after_rows)) == len(later), "post-249 inventory readback failed")
            require(
                all(after_rows.get(("db/migrations", "db/migrations/" + name)) for name in later),
                "post-249 stamp missing after runner",
            )
            verify_post_249(contract, environment, later=list(later))
            print(f"Post-C0 migrations 250+ verified: {len(later)} exact runner stamps.")
        else:
            print(f"Post-C0 successor PLAN: {len(later)} later migration(s); no writes.")


def deliver(directory, *, plan=False, environment=None):
    env = dict(os.environ if environment is None else environment)
    files = inventory(directory)
    contract, pin = load_contract(env, plan=plan)
    version = contract["version"] if contract else transition.VERSION
    migrations = transition.release_migrations(version)
    require(
        all(files.get(name) == sha for name, sha in migrations.items()),
        "complete exact selected release inventory required",
    )
    transition.checked_sources(version)
    # Preserve the entrypoint's existing core/Timescale guard after dispatch,
    # but never reach schema replay or repair when this prerequisite is missing.
    core = json.loads(psql(CORE_SQL, env))
    require(
        isinstance(core, dict) and core.get("timescale") is True and core.get("core") is True,
        "Timescale extension and existing core schema required",
    )
    rows = ledger_rows(env)
    if version == transition.RESOURCE_VERSION:
        required = resource_timescale_version(rows)
        require(core.get("timescale_version") == required, f"resource qualification requires TimescaleDB {required}")
    if completed_resource_successor(files, rows, contract):
        deliver_resource_successor(directory, files, rows, contract, env, plan=plan)
        return
    pending = verify_inventory_ledger(files, rows, version=version)
    if plan:
        bundle = "240-248" if version == transition.RESOURCE_VERSION else "241-247"
        print(f"C0 PLAN: {pending} pending; atomic bundle={bundle}; contract_supplied={contract is not None}.")
        print("Read-only inventory check only; target fingerprints, execution and deployment remain unverified.")
        return
    sql = transition.emit_sql(contract, pin)
    sql_sha = hashlib.sha256(sql.encode()).hexdigest()
    print(f"C0 atomic delivery: contract_sha256={pin}; sql_sha256={sql_sha}", flush=True)
    psql(sql, env)
    verify_inventory_ledger(files, ledger_rows(env), after=True, version=version)
    psql(successor_probe(contract), env)
    count = "nine" if version == transition.RESOURCE_VERSION else "seven"
    print(f"C0 committed state verified: {count} exact stamps and both successor receipts/catalogs.")
    print("Ordinary application sessions, Argo health and live consumer adoption require separate verification.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migrations-dir", type=Path, required=True)
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args(argv)
    try:
        deliver(args.migrations_dir, plan=args.plan)
    except (OSError, ValueError, TypeError, OverflowError, subprocess.TimeoutExpired) as exc:
        # Only locally authored diagnostics may be surfaced. Never echo paths,
        # subprocess arguments, contract values or raw DB errors from exceptions.
        suffix = " " + str(exc) + "." if isinstance(exc, DeliveryError) else ""
        print("C0 delivery refused or unverified; no per-file fallback." + suffix, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
